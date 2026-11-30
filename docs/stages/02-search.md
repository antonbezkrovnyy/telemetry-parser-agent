# 2. Поиск кандидатов — `search.run`

Код: `src/parser_agent/activities/search.py`, `registry.py`, `indexing.py`.

## Назначение

Превратить `InitialInterpretation.search_query` в набор ссылок на сохранённые ревизии. Этап не вызывает LLM и не решает, подходит ли парсер. Любой кандидат затем обязан быть исполнен на RAW.

## Вход и выход

```python
SearchActivity(registry).run(
    observation: RawObservation,
    interpretation: InitialInterpretation,
) -> CandidateSet
```

`observation` в текущей реализации не используется внутри поиска; запрос берётся только из интерпретации. Выход содержит исходный query и список `CandidateReference(family_id, revision, score)`.

## Алгоритм

```text
result = registry.search(interpretation.search_query)
если result.candidates непуст:
    вернуть result
иначе:
    взять последнюю ревизию каждой Family
    вернуть все как кандидатов без score
```

Fallback на все последние ревизии предотвращает ложный вывод «новая Family» только из-за пустого индекса или неточного query. Если БД пуста, возвращается пустой список.

## Семантический поиск

Активен только при одновременно заданных `EMBED_API_MODEL`, `EMBED_API_BASE_URL`, `EMBED_API_KEY`.

1. Читаются только последние ревизии каждой Family, как и при lexical fallback. Это предотвращает рост ReAct context с числом ревизий.
2. Query кодируется через OpenAI-compatible embeddings.
3. Query vector и сохранённые vectors нормализуются.
4. Для каждой ревизии с embedding вычисляется dot product, эквивалентный cosine similarity.
5. Результаты сортируются по убыванию score.
6. Ревизии без embedding пропускаются.

Поиск не применяет минимальный порог score: при наличии embeddings все последние ревизии с embedding могут стать кандидатами. Более старые ревизии доступны только через точечный `get_parser_baseline`, а не через общий candidate search.

## Лексический fallback

Если embeddings не настроены:

1. Query разбивается по пробелам; термы приводятся к casefold и образуют set.
2. В текст включаются family_id, family_description_json и parser_description_json.
3. Score — доля термов, которые являются подстроками этого текста.
4. Нулевые score отбрасываются.
5. Результаты сортируются по убыванию.

Это не полноценный NLP-поиск: порядок слов, токенизация знаков и синонимы не учитываются.

## Побочные эффекты и ошибки

- Чтение SQLite под `Registry.lock`.
- Вызов embedding API при настройке провайдера.
- Сетевые/HTTP/форматные ошибки не перехватываются внутри activity; Temporal повторяет этап до трёх попыток.
- Нулевой embedding vector вызывает `ValueError`.

## Результат и дальнейший путь

`execution.run` загружает каждую точную ревизию. Отсутствующая на момент исполнения ревизия пропускается. Пустой результат исполнения затем приводит к `new_family`, даже если интерпретация содержала uncertainties.

## Наблюдение

Worker логирует `search.run` и длительность, включая сетевое время embeddings. Количество кандидатов в технический лог сейчас отдельно не выводится; фактический `CandidateSet` доступен в истории Temporal.

## Полный реальный пример

Все фактические результаты цепочки и их поля: [Cisco ASA по этапам](../example-asa.md).
