# 10. Сохранение ревизии — `registry.save`

Код: `src/parser_agent/activities/registry.py`, `registry.py`, `indexing.py`.

## Назначение

Сохранить проверенный план, синхронизировать используемые глобальные Grok-определения и создать отдельные индексы Family и parser. Модель не получает tool для сохранения Family.

## Вход и выход

```python
RegistryActivity(registry).save(plan: RevisionPlan) -> StoredRevision
```

## Сериализация

`Registry._plan_content` создаёт dict с ключами `parser`, `specification`, `record_schema`, `evidence`, `family_description`, `parser_description`, `verification`. Значения сериализуются с `ensure_ascii=False`. Первичный ключ таблицы — `(family_id, revision)`.

## Существующая ревизия

Семь JSON-колонок сравниваются с новыми в фиксированном порядке:

- другое содержимое → `ValueError("revision_exists_with_different_content")`;
- то же содержимое → `status="unchanged"`, повторный INSERT не выполняется.

В отличие от первоначальной версии, unchanged-путь продолжает синхронизацию Grok и оба ensure embeddings. Поэтому retry может восстановить отсутствующий индекс. Поле `indexed` содержит фактический результат `family_indexed and parser_indexed`, а не фиксированное false.

## Новая ревизия

1. INSERT в `parser_families`.
2. Commit ревизии.
3. Обход всех `plan.parser.patterns`.
4. Ensure Family embedding.
5. Ensure parser embedding.
6. Финальный commit.
7. Возврат StoredRevision.

## Синхронизация Grok registry

Для каждого GrokPattern:

1. Вызывается `get_grok(name)`.
2. Если имени нет, полное определение сохраняется через `save_grok`, включая examples и embedding.
3. Если имя есть и definition отличается, выбрасывается `grok_registry_conflict:<name>`.
4. Если definition совпадает, глобальная запись остаётся без изменений.

Description и positive/negative examples конкретной parser revision могут быть подробнее глобальных и не считаются конфликтом при неизменном definition. Явный вызов `save_grok_pattern` сам по себе строже и отклоняет любое отличие полной глобальной записи.

Pipeline не имеет patterns, поэтому обход пуст.

## Три индекса

При настроенных `EMBED_API_*`:

- `grok:<name>` — имя, definition и description каждого нового глобального паттерна;
- `family:<family>@<revision>` — family id, полная SemanticSpecification и FamilyDescription;
- `parser:<family>@<revision>` — family id, ParserDescription и полный ParserDefinition.

Без настройки провайдера каждый ensure возвращает false и не выполняет HTTP. Данные остаются доступными для лексического/fallback поиска.

При настройке:

1. SHA-256 содержимого позволяет пропустить неизменный embedding;
2. OpenAI-compatible client использует timeout=120, max_retries=2;
3. нулевой vector вызывает ValueError;
4. vector нормализуется L2;
5. INSERT/UPSERT обновляет entity_id.

## Транзакционная граница

Ревизия коммитится до синхронизации индексов. Это не единая транзакция. Однако повтор `registry.save` с идентичным планом получает unchanged и повторяет ensure, поэтому отсутствующие embeddings могут быть восстановлены. Если план изменился, первичный ключ запрещает незаметную подмену.

## Ошибки и дальнейший путь

Возможны SQLite, HTTP, zero vector, revision content conflict и Grok definition conflict. Temporal применяет до трёх attempts. `acceptance.create` использует StoredRevision.content. И saved, и unchanged возвращают итоговый `ResearchOutcome.status=created`.

## Полный реальный пример

Все фактические результаты цепочки и их поля: [Cisco ASA по этапам](../example-asa.md).
