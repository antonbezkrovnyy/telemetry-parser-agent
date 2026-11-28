# 1. Evidence Analysis — `interpretation.run`

Код: `activities/interpretation.py`, `evaluation.py`.

## Единственная задача

Проанализировать одну неизменённую RAW-запись и вернуть `InitialInterpretation`: смысл события, наблюдаемые значения, стабильные идентификаторы, участников, действие/результат, неопределённости и поисковый запрос.

Этап не ищет кандидатов, не строит record_schema, не исполняет Grok/pipeline, не выбирает reuse/new_family и не сохраняет Family.

## Вход и выход

```python
run(
    observation: RawObservation,
    previous_analysis: InitialInterpretation | None = None,
    review: ReviewReport | None = None,
) -> InitialInterpretation
```

Previous/review используются только при исправлении analysis issues. HumanMessage содержит observation, previous analysis и review в JSON либо null.

## Ровно два tools

- `probe_format` — необязательный детерминированный CEF/CSV/KV probe; промпт запрещает повторять его;
- `report_feedback` — сохранение конкретной persistent неопределённости через текущий Temporal activity context.

Нет Grok, try_parse, locate_value, registry search, Family/parser reads, web search или current_time. Вызов `locate_value` моделью не требуется: offsets вычисляет runner после ответа.

## Фактический системный промпт

```text
Build an independent evidence analysis as a tool-using ReAct agent. Do not design a final parser and do not save revisions. List every semantically relevant observed value in observed_values with an exact raw value, proposed_name, meaning, confidence and parser_requirement. proposed_name must be a capture-safe source identifier matching [A-Za-z_][A-Za-z0-9_]*, never a dotted taxonomy name or @field. Never calculate offsets yourself; leave occurrences empty because the runner locates values after the model response. Never invent values or semantic meanings. Use stable_identifiers only for stable event keys, never IP, timestamps, ports or hashes. Do not use Grok, parser execution, registry search or web research at this stage. Use probe_format only if its deterministic structural evidence is useful, and never repeat it. Do not perform open-ended research; finish as soon as the evidence analysis is complete. Mark ambiguous locations or meanings in uncertainties and use report_feedback for persistent limitations. Build search_query from event meaning rather than noisy values. If a previous review has analysis issues, correct those issues without repeating confirmed work.
```

Runner добавляет JSON Schema InitialInterpretation.

## Детерминированная обработка

`analysis_contract_issues` отклоняет observed values, которых нет в RAW, и дубли proposed_name. Pydantic запрещает dotted taxonomy/@field имена.

После этого `confirm_analysis` самостоятельно вычисляет все вхождения через string search, перезаписывает occurrences модели и заполняет `ambiguous_location`. Повторные значения не становятся глобальной uncertainty автоматически: capture может однозначно подтвердить смысл позже.

## Побочные эффекты

- `probe_format`: только локальные вычисления;
- `report_feedback`: запись feedback в настроенную SQLite;
- никаких embeddings/web/LLM tools внутри этапа, кроме самого вызова модели.

## Лимиты и ошибки

- Используется общий ReAct recursion limit 30, но этап спроектирован завершаться без серии tool calls.
- Ошибка tool возвращается модели через middleware.
- Неверный JSON/semantic contract получает до трёх финальных ответов.
- Исключение activity получает три Temporal attempts.
- Review analysis issues вызывает корректировку с previous_analysis/review.

## Проверенный запуск

Команда:

```bash
uv run parser-agent-stage interpretation.run \
  --input examples/stages/interpretation.json \
  --output output/interpretation.json
```

На настоящей модели и Docker Temporal пример Cisco ASA завершился успешно за 48 секунд. Результат записан в `output/interpretation.json` и содержит подтверждённые occurrences, включая явные `ambiguous_location` для повторяющихся значений.

## Формат фактического output-файла

`output/interpretation.json` — это чистый JSON `InitialInterpretation`, без workflow/logs/обёртки. Это анализ наблюдения, а не готовый parser и не финальный record события.

### Верхнеуровневые поля

| Поле | Содержимое | Источник |
|---|---|---|
| `summary` | Развёрнутое смысловое описание события. | Модель |
| `envelope` | Предполагаемый внешний конверт или null. Это гипотеза, а не критерий решения. | Модель |
| `payload` | Предполагаемое тело или null. Граница с envelope не считается доказанной. | Модель |
| `identifiers` | Все наблюдаемые идентификаторы, включая потенциально динамические. | Модель |
| `stable_identifiers` | Только стабильные ключи события; пустой список означает отсутствие подтверждённого ключа. | Модель |
| `observed_values` | Список значений и их смыслового контракта. | Модель + runner для occurrences |
| `participants` | Смысловые участники взаимодействия. | Модель |
| `action` | Непосредственно наблюдаемое действие или null. | Модель |
| `result` | Непосредственно наблюдаемый результат или null. | Модель |
| `uncertainties` | Неоднозначности, ограничения и вопросы для следующих этапов. | Модель |
| `search_query` | Смысловой запрос для поиска существующих ревизий. | Модель |

### Поле `observed_values`

Каждый элемент содержит:

| Поле | Значение |
|---|---|
| `value` | Точная подстрока RAW. Runner отклоняет observed value, если его нет в исходной записи. |
| `proposed_name` | Capture-safe предлагаемое имя поля, например `source_ip`, а не `source.ip`. |
| `meaning` | Смысл по мнению модели; это не детерминированное доказательство назначения значения. |
| `confidence` | `observed`, `inferred` или `hypothesis`. |
| `parser_requirement` | `required_output`, `optional_output`, `free_text` или `unknown`. |
| `occurrences` | Все точные вхождения значения, вычисленные runner. |
| `ambiguous_location` | True, если точная подстрока встречается более одного раза. |

`required_output` означает обязательность для допустимой записи варианта. `optional_output` допускает законное отсутствие. `free_text` обозначает свободный текст, `unknown` — отсутствие безопасного правила.

### Offsets

Каждый occurrence имеет `start` и `end` в формате Python `[start:end]`:

- нумерация символов начинается с нуля;
- start входит, end не входит;
- это индексы символов Unicode, а не байты.

Пример:

```json
{
  "value": "106100",
  "occurrences": [{"start": 48, "end": 54}],
  "ambiguous_location": false
}
```

Если `value="1"` найдено 18 раз, это не означает 18 значений hit_count. Это означает, что текстового поиска недостаточно и parser должен использовать контекст вроде `hit-cnt ` или конкретный capture.

### Confidence и смысл

`observed` не превращает произвольную интерпретацию в факт. Для opaque значений возможны:

- value присутствует в RAW;
- confidence=inferred/hypothesis;
- meaning не подтверждён полностью.

Например, назначение второго значения `0x00000000` остаётся гипотезой и должно проверяться позже, а не превращаться в уверенное правило.

## Нужно ли всё это следующему этапу

**Весь объект сохраняется, но разные поля нужны разным этапам.** Непосредственно следующий `search.run` использует только часть данных.

| Поле | Непосредственные/последующие потребители |
|---|---|
| `search_query` | `search.run` — семантический или лексический поиск. |
| `identifiers` | `decision.run` — проверка предварительного `new_variant`. |
| `uncertainties` | `decision.run` — ветка `unknown` при неуспешных кандидатах; analysis/review. |
| `stable_identifiers` | `revision.run` — генерация family id для новой Family. |
| `observed_values` | `execution.run` и `verification.*` — coverage; `specification.run` — обязательные поля; `construction.run` — expected captures; `review.run` — проверка полноты. |
| `occurrences`, `ambiguous_location` | Доказательства расположения и неоднозначности для review/audit; coverage использует прежде всего name/value/materialized record. |
| `summary`, `envelope`, `payload`, `participants`, `action`, `result` | Контекст модели для specification/construction/review; не управляют детерминированным решением сами по себе. |

Поэтому нельзя оставить только `search_query` и выбросить остальное: уже `execution.run` получает полную интерпретацию для coverage.

## Передача результата в `search.run`

Для ручного изолированного запуска следующего этапа весь объект из `output/interpretation.json` становится значением аргумента `interpretation`:

```json
{
  "observation": {
    "raw": "<тот же RAW, что был на первом этапе>",
    "source": {},
    "target": "research"
  },
  "interpretation": "<полный JSON-объект из output/interpretation.json, не строка и не путь к файлу>"
}
```

Затем:

```bash
uv run parser-agent-stage search.run \
  --input <search-input.json> \
  --output output/candidates.json
```

`search-input.json` должен быть настоящим JSON-объектом: вместо показанной строки-заполнителя вставляется сам вложенный объект. StageWorkflow автоматически восстанавливает его как `InitialInterpretation` через Pydantic TypeAdapter.

Важно сохранять тот же RAW между этапами. Runner не связывает файлы автоматически по содержимому: при ручном запуске пользователь отвечает за выбор согласованных входов.

## Полный реальный пример

Все фактические результаты цепочки и их поля: [Cisco ASA по этапам](../example-asa.md).
