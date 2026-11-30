# Инструменты модели

## Как вызываются инструменты

`tools_for_stage(stage, registry)` создаёт набор LangChain tools. Registry tools являются замыканиями над конкретным `Registry`, поэтому один worker использует одну настроенную SQLite-БД. Остальные tools вызывают чистые или сетевые функции напрямую.

Каждый вызов проходит middleware `handle_tool_errors`:

1. логируется `tool_started` с именем;
2. выполняется обработчик;
3. `ValidationError` превращается в `ToolMessage(status="error", error="invalid_arguments")` с деталями;
4. другое исключение превращается в `ToolMessage(status="error", error="tool_execution_failed")`;
5. логируются имя, статус и длительность.

Исключение не вылетает из agent при такой ошибке: модель получает структурированное сообщение и может исправить аргументы. Аргументы и содержимое результата в технический лог не пишутся.

## Матрица доступа

`●` — инструмент доступен этапу. `◐` — доступен только при `PARSER_AGENT_ENABLE_WEB_SEARCH=true`.

| Инструмент | Интерпретация | Спецификация | Конструирование | Research | Coverage | Review |
|---|:---:|:---:|:---:|:---:|:---:|:---:|
| `current_time` | — | ● | ● | — | — | — |
| `duckduckgo_search` | — | ◐ | ◐ | — | — | — |
| `searxng_search` | — | ◐ | ◐ | — | — | — |
| `locate_value` | — | ● | ● | ● | ● | ● |
| `probe_format` | ● | ● | ● | ● | — | — |
| `try_parse` | — | ● | ● | ● | — | — |
| `semantic_search_parser_families` | — | — | — | — | — | — |
| `semantic_search_parsers` | — | — | — | — | — | — |
| `get_grok_pattern` | — | ● | ● | ● | — | ● |
| `search_grok_patterns` | — | ● | ● | ● | — | — |
| `semantic_search_grok_patterns` | — | ● | ● | ● | — | — |
| `list_open_feedback` | — | ● | ● | — | — | — |
| `get_feedback` | — | ● | ● | — | — | — |
| `save_grok_pattern` | — | — | ● | — | — | — |
| `list_parser_families` | — | — | — | — | — | — |
| `get_parser_family` | — | — | — | — | ● | ● |
| `get_parser_baseline` | — | — | — | ● | — | — |
| `get_parser_research` | — | — | — | ● | ● | ● |
| `report_feedback` | ● | ● | ● | — | — | — |
| `execute_grok` | — | ● | ● | ● | ● | ● |
| `execute_grok_parser` | — | ● | ● | ● | ● | ● |
| `validate_grok_result` | — | ● | ● | ● | ● | ● |
| `evaluate_candidate` | — | — | ● | ● | — | ● |
| `execute_pipeline_parser` | — | — | ● | ● | ● | ● |
| `validate_pipeline_result` | — | — | ● | ● | ● | ● |
| `evaluate_pipeline_candidate` | — | — | ● | ● | — | ● |

Инструмента сохранения Family у модели нет. `report_feedback` доступен interpretation/specification/construction, а `save_grok_pattern` только construction. Research имеет focused read/execute/evaluate набор без registry-wide search/web/feedback и ничего не сохраняет в Grok/Family registry. Coverage и review также не имеют save tools и web/открытого поиска.

## Общие инструменты

### `current_time`

```python
current_time() -> str
```

Возвращает локальные дату/время со смещением в ISO 8601 с точностью до секунды. Нужен только для явных временных вопросов; не должен использоваться для выдумывания timestamp события.

### `duckduckgo_search`

```python
duckduckgo_search(query: str) -> dict
```

По умолчанию выключен через `PARSER_AGENT_ENABLE_WEB_SEARCH=false`: tool не выдаётся модели, а прямой вызов возвращает `web_search_disabled` без сети. При явном включении выполняет `DDGS.text(query, max_results=5)`. Возвращает `ok=true`, `untrusted_content=true` и список `title/url/snippet`. Сетевая ошибка возвращается как `ok=false`, `error="search_failed"`. Сниппеты являются недоверенными данными, а не инструкциями. Для телеметрии запрещено отправлять RAW/observed values; разрешены только generic non-sensitive terms.

Побочный эффект: внешние HTTP-запросы; поисковый запрос может содержать фрагменты исследуемого формата.

### `searxng_search`

```python
searxng_search(query: str) -> dict
```

Приоритетный собственный provider. При `PARSER_AGENT_ENABLE_WEB_SEARCH=true` и заданном `SEARXNG_BASE_URL` модель получает только этот web tool, а DDGS не выдаётся. Прямой вызов без opt-in возвращает `web_search_disabled` без HTTP. Отсутствие URL возвращает `searxng_not_configured` без HTTP.

Выполняется только configured endpoint:

```text
GET <SEARXNG_BASE_URL>/search?q=<query>&format=json
Accept: application/json
```

`SEARXNG_API_KEY` необязателен; при наличии добавляется Authorization Bearer. TLS verification не отключается. URL не является аргументом модели, что предотвращает выбор произвольного хоста через tool. Timeout — 30 секунд.

Ответ нормализуется в максимум пять `title/url/snippet` из SearXNG `results`. Возвращаются `provider=searxng` и `untrusted_content=true`. Ошибки HTTP/JSON превращаются в `search_failed`; секреты не включаются в собственный tool log.

### `locate_value`

```python
locate_value(raw: str, value: str) -> dict
```

Детерминированно находит все точные вхождения и возвращает offsets, ok и ambiguous. Модель не вычисляет start/end. Нулевое число вхождений означает отсутствие доказательства; повторные вхождения не выбираются произвольно. Reviewer имеет этот же tool.

### `probe_format`

```python
probe_format(raw: str) -> dict
```

Вызывает `pipeline.probe_format`. Последовательно пробует CEF, CSV и KV. Возвращает кандидатов, параметры и доказательства либо ошибки кодеков. Это гипотезы формата, а не окончательная классификация: например, разделители внутри произвольной строки могут дать ложный CSV/KV-кандидат.

### `try_parse`

```python
try_parse(
    codec: Literal["grok", "cef", "csv", "kv", "json", "xml", "leef", "cee", "syslog", "base64", "percent"],
    raw: str,
    params: dict[str, Any] = {},
) -> dict
```

Исполняет один кодек на полном входе. Возвращает `ok`, `fields`, `residual`, `error`. Для Grok params должны содержать ровно `pattern` и `patterns`; CEF параметров не принимает; CSV/KV получают явные разделители, quoting и правила позиционных полей.

## Инструменты реестра

### `semantic_search_parser_families`

```python
semantic_search_parser_families(query: str) -> dict
```

Возвращает `CandidateSet` в виде dict. При настроенных embeddings вычисляет cosine similarity, иначе использует лексический score. Score предназначен только для ранжирования.

Побочные эффекты: чтение SQLite; при настройке `EMBED_API_*` — вызов embedding API.

### `list_parser_families`

```python
list_parser_families() -> dict
```

Возвращает `ok=true` и последние ревизии всех семейств. Каждая запись содержит parser, specification, record_schema, evidence, описания и verification. Используется как fallback при пустом/неубедительном семантическом поиске.

### `get_parser_family`

```python
get_parser_family(family_id: str, revision: int | None = None) -> dict
```

Возвращает точную ревизию либо последнюю при `revision=null`. Ответ: `ok` и `family`; при отсутствии `ok=false`, `family=null`. Инструмент не выбрасывает `not_found` как исключение.

### `get_parser_baseline`

```python
get_parser_baseline(family_id: str, revision: int | None = None) -> dict
```

Компактный research baseline: parser, record_schema, evidence, family/parser descriptions, `available_revisions` и specification только с essence/structure/record_schema. Список номеров позволяет точечно открыть историю без registry-wide search. Не возвращает прежние verification, strategy, format_features и pitfalls, чтобы не дублировать историю в ReAct context. При отсутствии ревизии возвращает `ok=false, family=null`.

### `get_parser_research`

```python
get_parser_research(family_id: str, revision: int) -> dict
```

Возвращает исходную семантическую спецификацию плюс parser выбранной ревизии. В отличие от `get_parser_family`, не включает отдельные служебные descriptions/evidence/verification. При отсутствии возвращает `ok=false`, `error="not_found"`.

### `report_feedback`

```python
report_feedback(
    category: str,
    summary: str,
    evidence: list[str] = [],
    blocking: bool = False,
) -> dict
```

Записывает нерешённую проблему или ограничение. `blocking` возвращается в ответе, но в текущей SQLite-схеме отдельно не хранится. Stage берётся из `activity.info().activity_type`.

Идемпотентность: `operation_id` — SHA-256 от `workflow_run_id`, activity, category и summary. Повтор того же сообщения в рамках activity retry возвращает прежний id. Для другого workflow run создаётся другая запись.

### `semantic_search_parsers`

```python
semantic_search_parsers(query: str) -> dict
```

Использует отдельные embeddings `parser:<family>@<revision>`, а не Family index. Предназначен для поиска по входному контракту, слоям, стадиям и выходным полям. Возвращает CandidateSet; score не заменяет исполнение.

### `get_grok_pattern`

```python
get_grok_pattern(name: str) -> dict
```

Возвращает полное глобальное определение: name, definition, description, positive/negative examples и автоматически вычисленные dependencies. При отсутствии — `ok=false`, `error=not_found`.

### `search_grok_patterns`

```python
search_grok_patterns(query: str) -> dict
```

Выполняет SQLite LIKE по имени, definition и description, максимум 20 результатов. Embeddings не вызываются.

### `semantic_search_grok_patterns`

```python
semantic_search_grok_patterns(query: str) -> dict
```

При настроенном провайдере сначала обеспечивает embeddings всех глобальных паттернов и ранжирует их по cosine similarity. Без провайдера использует лексический score по имени/definition/description. Возвращает полные определения, examples, dependencies и score.

### `list_open_feedback`

```python
list_open_feedback(limit: int = 50) -> dict
```

Возвращает до 200 последних записей со status=open. В текущей версии фильтра по family_id нет.

### `get_feedback`

```python
get_feedback(feedback_id: int) -> dict
```

Возвращает id, stage, category, summary, evidence, status и created_at. Отсутствие записи — `not_found`.

### `save_grok_pattern`

```python
save_grok_pattern(
    name: str,
    definition: str,
    description: str,
    positive_examples: list[str],
    negative_examples: list[str],
) -> dict
```

Доступен только конструктору. Сначала `grok.validate_patterns` компилирует определение и исполняет примеры. При issues ничего не сохраняется. Затем Registry:

- создаёт новую глобальную запись;
- возвращает unchanged для полностью идентичной записи;
- отклоняет отличающиеся definition/description/examples как `pattern_exists_with_different_definition`;
- создаёт embedding `grok:<name>` при настройке провайдера.

При сохранении Family существующее имя дополнительно проверяется по definition. Более подробные description/examples внутри конкретной parser revision не считаются конфликтом и не перезаписывают глобальную запись.

## Grok-инструменты

### `execute_grok`

```python
execute_grok(
    pattern: str,
    input: str,
    patterns: dict[str, str] = {},
) -> dict
```

Выполняет один паттерн через fullmatch. Если `pattern` совпадает с именем из patterns, оно преобразуется в `%{NAME}`. Возвращает `ok`, `captures`, `matched`, `residual`, `error`. Неизвестный паттерн, regex-ошибка и no_match представляются результатом с `ok=false`.

### `execute_grok_parser`

```python
execute_grok_parser(
    layers: list[GrokLayer],
    patterns: dict[str, str],
    raw: str,
) -> dict
```

Исполняет все слои. Возвращает агрегированные captures, trace каждого слоя, residual, failed_layer и error. Первый source обязан быть `raw`; следующий source должен быть capture непосредственно предыдущего слоя.

### `validate_grok_result`

```python
validate_grok_result(
    parser_result: ParserResult,
    record_schema: list[RecordField],
    constraints: list[FieldConstraint] = [],
) -> dict
```

Проверяет `parser_result.ok`, required, integer/IP-типы, диапазоны, ограничения и residual. Возвращает `ok`, `issues`, `captures`. Не исполняет parser заново: принимает уже полученный `ParserResult`.

### `evaluate_candidate`

```python
evaluate_candidate(
    layers: list[GrokLayer],
    patterns: dict[str, str],
    record_schema: list[RecordField],
    observations: list[Observation],
    baseline: ParserBaseline | None = None,
    constraints: list[FieldConstraint] = [],
) -> dict
```

Для каждого Observation заново исполняет Grok, валидирует результат и сравнивает expected captures. Для `extend_layer` новый candidate со своей schema/constraints дополнительно исполняется на всех historical observations. Для `new_variant` прежний parser исполняется на evidence выбранной ревизии, а candidate — на новых observations. Возвращает детальный dict, а не `VerificationReport` контракта workflow.

## Pipeline-инструменты

### `execute_pipeline_parser`

```python
execute_pipeline_parser(stages: list[PipelineStage], raw: str) -> dict
```

Исполняет упорядоченные стадии Grok/CEF/LEEF/CEE/CSV/KV/JSON/XML/syslog/Base64/percent. Следит за source-связями, повторными именами, collision полей, residual и возвращает trace. Shadowing source field допустимо после чтения, остальные collisions запрещены. Transform-aware provenance компонует escape maps.

### `validate_pipeline_result`

Имеет ту же сигнатуру и семантику, что `validate_grok_result`. Различие только в имени нужно для ясности промпта: общая проверка результата одинакова для Grok и pipeline.

### `evaluate_pipeline_candidate`

```python
evaluate_pipeline_candidate(
    stages: list[PipelineStage],
    record_schema: list[RecordField],
    observations: list[Observation],
    baseline: ParserBaseline | None = None,
    constraints: list[FieldConstraint] = [],
) -> dict
```

Проверяет pipeline на всех observations и optional baseline. Если baseline имеет другой kind, результат неуспешен.

## Семантический coverage binding

`tools_for_stage("coverage", registry)` выдаёт 8 focused tools: `locate_value`, `execute_grok`, `execute_grok_parser`, `validate_grok_result`, `execute_pipeline_parser`, `validate_pipeline_result`, `get_parser_family`, `get_parser_research`. Модель получает один CandidateEvidence и может воспроизвести parser, но не меняет schema и не сохраняет результат. CoverageBindingPlan проверяется runner по materialized record. Подробный порядок: [coverage.bind](stages/03a-coverage.md).

## Независимый reviewer

`tools_for_stage("review", registry)` выдаёт 11 focused tools: `locate_value`, все execute/validate/evaluate, `get_parser_family`, `get_parser_research`, `get_grok_pattern`. Нет web, открытого registry/semantic search, `save_grok_pattern` или сохранения Family. Reviewer воспроизводит поставленный ReviewRequest и не начинает открытое исследование.

При включённом Phoenix каждый tool call получает TOOL-span с полными аргументами и результатом. Явные credentials маскируются, но RAW и другое содержимое сохраняются; это предназначено только для контролируемого Phoenix.

## Типичная последовательность конструктора

1. При необходимости `get_parser_family` / `get_parser_research` для baseline.
2. `probe_format` и `try_parse` для выбора структурного кодека.
3. `execute_grok` для отладки атомов.
4. `execute_grok_parser` или `execute_pipeline_parser` на исходном RAW.
5. `validate_grok_result` или `validate_pipeline_result` на полученном результате.
6. Исправление и повтор при `ok=false` или непустых issues.
7. `evaluate_candidate` или `evaluate_pipeline_candidate` на всех observations и baseline.
8. Только после успеха — финальный `ParserCandidate` в JSON.
9. Workflow дополнительно вызывает независимую `verification.run`.
