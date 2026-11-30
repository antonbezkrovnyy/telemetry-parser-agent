# AGENTS.md

## Назначение

Репозиторий содержит отдельный поэтапный агент исследования телеметрии. Temporal отвечает за длительную оркестрацию, повторы activities и восстановление; LangChain — за вызовы модели; Pydantic — за контракты; SQLite — за реестр ревизий.

Краткое описание запуска, наблюдения, ошибок и ответственности каждого файла находится в `README.md`. Подробный комплект начинается с `docs/README.md`: архитектура, контракты, каталог tools, parsing, operations и отдельная страница каждого этапа. При добавлении, удалении, переименовании или изменении назначения файла обновляйте таблицы в `README.md` и соответствующие страницы `docs/`. Промпты, лимиты, inputs/outputs и наборы tools в документации должны совпадать с кодом.

## Основные команды

```bash
uv sync
uv run python -m compileall -q src tests
uv run ruff check src tests
uv run ruff format --check src tests
uv run mypy
uv run pytest -q --cov=src/parser_agent --cov-branch --cov-report=term-missing
uv run parser-agent-run --help
uv run parser-agent-stage --help
docker compose up -d
uv run parser-agent-worker
uv run parser-agent-run '<сырая запись>'
docker compose down
```

Не выводите содержимое `.env` и не добавляйте его в Git. Для реальной проверки используются `PARSER_AI_*` и, при наличии, `EMBED_API_*` из локального `.env`.

## Архитектурные инварианты

- Полный исследовательский порядок находится в `ParserAgentWorkflow`; `StageWorkflow` является generic одноactivity runner и не содержит бизнес-последовательности.
- Каждая activity должна быть одновременно зарегистрирована в `runtime.py` и описана в `stage_definitions.py`; тест whitelist сравнивает эти наборы.
- Workflow должен оставаться детерминированным: никаких обращений к БД, сети, файлам, часам, случайным значениям и переменным окружения внутри workflow.
- I/O и вызовы модели выполняются в activities. Синхронные activities запускаются через `ThreadPoolExecutor`.
- Worker получает связанные методы вроде `activity.run`, а не произвольные экземпляры классов.
- Worker должен включать `ActivityLoggingInterceptor`: логируются имя activity, workflow/run, попытка и длительность. Не добавляйте в технические логи сырые записи, аргументы, ответы модели и секреты.
- `ParserAgentWorkflow.progress` должен оставаться read-only query и возвращать `WorkflowProgress`. Изменения текущего этапа выполняются детерминированно в `_execute`.
- Клиент и тестовый Temporal environment должны использовать `pydantic_data_converter`.
- Входы и выходы этапов описываются в `contracts.py`; не передавайте неструктурированные словари между этапами без необходимости.
- Полная `SemanticSpecification` сохраняется вместе с ревизией: ветка `reuse` обязана вернуть тот же ответ без вызова модели для спецификации и конструирования.
- Первое наблюдение кандидата обязано содержать исходную `RawObservation.raw` дословно. Нельзя заменять её выдуманными примерами.
- В Grok нет встроенных пользовательских паттернов. Каждый `%{NAME}` должен иметь определение в `ParserDefinition.patterns`.
- Глобальный `grok_patterns` registry, полные описания/examples, поиск и semantic index являются обязательной частью parser-агента. Не заменяйте их только вложенными в Family regex без глобальной записи.
- Независимая проверка включает dynamic source paths, `validate_patterns` и конфликты глобальных Grok definitions. Ошибки source исправляются в specification runner, а не в неизменяющем спецификацию конструкторе.
- Модельные этапы используют `create_agent`, native tool calls, `streaming=True` и `handle_tool_errors`. Не заменяйте это одноразовым structured output: модель обязана получать фактические результаты инструментов и исправлять кандидат.
- Набор tools выдаётся через `tools_for_stage` отдельно для interpretation/specification/construction/research/coverage/review. Новый инструмент должен иметь типизированные аргументы, понятное назначение и логирование без аргументов/raw.
- LangChain ограничен 30 шагами на модельный этап и 12 на focused review; невалидный финальный JSON имеет три попытки. GraphRecursionError преобразуется в non-retryable ApplicationError. Не делайте эти контуры бесконечными и не выдавайте reviewer открытые search/web tools.
- Не обходите проверку кандидата и не сохраняйте `verification.ok=false` как обычную ревизию.
- `matched` и сохранение требуют исполнения, output contract, observed coverage и independent review. Пустой residual не доказывает полноту.
- Verification вычисляет extraction-quality issues: opaque_analysis, broad_capture_without_role и structured_terminal_value. Не заменяйте их reviewer judgment. Terminal nested structure >25% RAW проверяется через json.loads/probe_format/ip:port; raw/residual/internal captures исключены.
- Для каждого stable identifier verification исполняет candidate на фактическом observation.raw и на negative probe с заменой anchor на NUL той же длины. Исходный результат обязан пройти schema/constraints, а negative — перестать проходить. Dispatch обязан содержать anchor либо его наблюдаемое constrained value; отсутствие доказанного anchor и несогласованный dispatch отклоняются как payload_anchor_missing/payload_anchor_incoherent. Не заменяйте это поиском подстроки в сериализованном Grok.
- При разных analysis/parser именах `coverage.bind` только предлагает CoverageBinding; runner проверяет exact/contains/decomposes по materialized record. Нельзя принимать binding по одному совпадающему value, повторно использовать одно record field, закрывать required mismatch или терять bindings при verification.reuse. В одном evaluation вызываются не более двух coverage.bind с наибольшими scores, чтобы сохранить общий model budget.
- Наследуемые bindings отбрасываются при record_fields вне новой schema и при точном direct match observed_name/value в materialized record: direct coverage имеет приоритет. Если требуется нормализация значения, binding обязан сохраняться.
- После rejected alias reuse, если bound observed_name отсутствует в старой schema, specification.run выполняется до первого construction с previous_specification и review. Не создавайте поздний отдельный alignment repair после construction.
- Workflow передаёт CoverageReport выбранного baseline в verification.run нового candidate, включая repair iterations. Evaluate отбрасывает bindings с target fields вне новой schema; это не должно обходить direct coverage или оставшиеся relation checks.
- LLM не вычисляет offsets. На первом этапе runner вызывает string search после ответа; модель не вызывает locate_value. Повторные вхождения отмечаются на ObservedValue, без произвольного выбора.
- Каждый исполненный capture обязан иметь CaptureSpan с абсолютными character/UTF-8 offsets и layer. Вложенные offsets вычисляются от source capture, не LLM. Verification требует complete spans, проверяет bounds/value/bytes, duplicates и partial overlaps; parent→child containment допустим.
- Для decoded/transformed sources offsets проходят через составные ProvenanceSegment maps со всеми parent transforms. Нельзя прибавлять parent span к decoded value. Отсутствие map — missing_source_map.
- Pipeline разрешает duplicate fields только при полностью совпадающем значении; конфликтные значения отклоняются. Source field может быть перезаписан следующей стадией после чтения.
- Лимиты: RAW <=1 MiB, <=8 layers/stages, JSON/XML depth <=16, <=1024 output fields. JSON parser отклоняет duplicate keys, malformed input, non-scalar selections и превышения лимитов.
- XML использует stdlib expat и span-aware attribute/text parsing. DTD/ENTITY запрещены. CDATA, comments, entities и numeric character refs имеют точные spans/maps; fields mapping использует capture-safe names.
- LEEF поддерживает v1/v2, tab/caret/hex delimiters и escaped extensions. CEE обрабатывается как JSON: Event object или flat CEE fields, optional `@cee:` prefix. Не смешивайте LEEF/CEE с CEF-подобным key=value разбором.
- Syslog RFC3164 допускает optional year/app/PID, RFC5424 — NILVALUE, BOM и structured data. SD escapes имеют maps. Пустой MSG не материализуется; parent spans проверяются только против final capture layer.
- Base64/percent decode stages используют строгий UTF-8 и codepoint→encoded group maps. Overlap/duplicate spans отклоняются только для verbatim=true: encoded groups у разных полей могут совпадать законно.
- `interpretation.run` имеет только `probe_format` и `report_feedback`. Запрещены Grok/try_parse/registry/web/current_time; первый этап должен завершать evidence analysis без открытого исследования.
- RecordField.name и ObservedValue.proposed_name обязаны быть capture-safe `[A-Za-z_][A-Za-z0-9_]*`. Не используйте dotted taxonomy/@field в parser; это ответственность последующего mapping.
- Специальное raw-поле называется только `raw` и имеет source `$`. Одиночное `raw_message` канонизируется в `raw` после specification.run; duplicate `raw` не скрывается.
- Envelope/payload не управляют extend_layer. Окончательный kind определяет `decision.classify` по фактическому diff baseline и кандидата.
- Для одного успешно исполненного кандидата с доказанным coverage и только required_output_contract_mismatch decision.run выбирает new_variant с baseline даже при unrelated uncertainties. Остальные неоднозначные несовпадения направляются в research, без static-token или highest-score эвристик.
- `research.run` — ReAct fallback для выбора baseline и конструирования. Он получает 15 focused read/execute/evaluate tools без registry-wide search/web/save и компактные CandidateEvidence без дублирующих RAW trace/spans/messages. `get_parser_baseline` не возвращает прежние verification/strategy/format_features/pitfalls; specification/construction также лишены registry-wide Family tools. Возвращает ResearchProposal с extend_layer/new_variant/new_family либо unknown без specification/candidate. Runner проверяет specification, наличие и соответствие baseline в SQLite и дословную исходную RAW. Proposal заменяет specification+construction только на текущей итерации; дальше обязательны verification/review/classify/save, а parser repairs используют construction.
- Parser-агент извлекает наблюдаемый синтаксис, а не нормализует семантику. Не добавлять derived fields, arithmetic relations или semantic consistency gates как acceptance requirements.
- FamilyDescription описывает стабильный класс события; текущие dynamic IP/ports/timestamps/counters в него не копируются. Construction prompt обязан включать stable identifiers дословно в dispatch и закреплять их parser syntax/equals constraint; одной структурной формулировки недостаточно.
- Каждое принятое создание/reuse записывается в `parser_evidence`; старая ревизия не мутирует. Полный ledger сохраняется для аудита. Для `extend_layer` baseline получает не более 100 равномерно распределённых evidence из объединённой истории Family, и новый candidate с его schema/constraints исполняется на всех historical observations. Для `new_variant` baseline содержит evidence только выбранной ревизии: прежний parser проверяется на ней, а специализированный candidate — на новых observations; historical fallback сохраняет старые варианты.
- `revision_id` вычисляется SHA-256 от canonical JSON parser/specification/record_schema/descriptions без evidence/verification. RevisionPlan проверяет соответствие id содержимому. Одинаковый hash дедуплицируется, evidence объединяется для acceptance; старые NULL вычисляются при чтении без backfill.
- Перед INSERT нового parser выполняйте cross-family check на representative start/middle/end evidence (максимум 3 на Family) с полной validate_result. `cross_family_match` запрещён. Regex-вычисление и snapshot создаются вне write-lock; BEGIN IMMEDIATE сравнивает snapshot и повторяет check только при изменении реестра, сохраняя атомарность без постоянной блокировки.
- RAW >1 MiB отклоняется в `ParserAgentWorkflow.run` и `interpretation.run` до вызова модели, а не только в parsing. Это non-retryable `input_too_large` без RAW в логах.
- Reviewer не имеет save tools и не может принять кандидата при verification failure. Historical baseline observations предназначены для регрессии и могут отличаться от текущего RAW; это не defect. Только confidence=observed required/optional values участвуют в deterministic coverage.
- `ParserAgentWorkflow` объявлен с `failure_exception_types=[StageFailure]`: исчерпание лимитов обязано завершать workflow, а не бесконечно повторять workflow task. Activity interceptor переводит StageFailure в ApplicationError с StageError details и non_retryable=not retryable.
- Не печатайте exception messages/tracebacks с input payload в activity logs. Только тип или стабильный код ошибки.
- Embedding/lexical Family search возвращает только latest revision каждой Family; история доступна точечно через `get_parser_baseline.available_revisions`. Embedding search фильтрует model_name и требует одинаковую размерность vectors. Grok expansion ограничен 100000 символов до compile.
- Temporal ports публикуются только на 127.0.0.1. Web tools выключены по умолчанию через PARSER_AGENT_ENABLE_WEB_SEARCH=false; сниппеты всегда untrusted, RAW/observed values в web query не отправляются.
- При web opt-in и SEARXNG_BASE_URL модель получает только searxng_search, а DDGS не добавляется. Endpoint берётся только из конфигурации, не из аргументов модели; TLS verification не отключается.
- Phoenix использует ручные CHAIN/LLM/TOOL spans и полные activity/agent/model/tool inputs/outputs, включая RAW. Не включайте auto-instrumentation. Явные credentials и Bearer values маскируются рекурсивно; произвольные секреты внутри RAW этим не гарантированно обнаруживаются. Phoenix должен оставаться в контролируемом private/local контуре.
- Token counts берутся только из фактических usage metadata; отсутствие usage не является нулём и не оценивается.
- Каждый model response должен получать LLM-span; callback должен закрывать span и при ошибках. Token usage logging/Phoenix не должен менять контракт результата этапа.
- На каждом model response attempt отправляется `activity.heartbeat({"stage", "attempt"})` без RAW. HTTP timeout берётся из `PARSER_AI_TIMEOUT_SECONDS`.

## Добавление или изменение этапа

1. Определите или измените Pydantic-контракт.
2. Реализуйте activity с уникальным явным именем `@activity.defn(name="...")`.
3. Зарегистрируйте связанный метод в `runtime.py`; для модельного этапа выдайте только необходимый набор через `tools_for_stage`.
4. Добавьте вызов в `workflow.py` с явным `result_type`; для исправлений передавайте типизированный отчёт об ошибке.
5. Сохраните детерминизм workflow и идемпотентность повторяемых операций записи.
6. Обновите граф и файловую ответственность в `README.md`, страницу этапа, `docs/architecture.md`, `docs/contracts.md` и `docs/tools.md` в затронутой части.
7. Проведите реальный end-to-end запуск, если изменение затрагивает оркестрацию или адаптеры.

## Ошибки и повторы

Текущая политика является частью поведения системы:

- activity: по умолчанию до трёх попыток и `start_to_close_timeout` 180 секунд; значения передаются в workflow через input args и могут быть переопределены через Settings, без чтения env внутри workflow;
- повтор activity использует те же входы и не является возвратом на предыдущий этап;
- `verification.ok=false` возвращает предыдущего кандидата и `VerificationReport` в `construction.run`;
- разрешены три repair iterations construction/verification/review и не более восьми model activity invocations на workflow, включая coverage.bind; после исчерпания ревизия не сохраняется;
- issues направляются владельцу: analysis, specification или parser; deterministic specification coverage issues (`contract_source_mismatch`, `observed_field_not_declared`, `required_output_contract_mismatch`, `unmaterialized_dynamic_field`, `unproven_optional_field`) не отправляются в бесполезный parser-only цикл;
- не увеличивайте и не удаляйте лимит без отдельного требования; каждая итерация должна оставаться отдельной Temporal activity и отображаться в истории;
- финальный независимый `verification.run` обязателен даже после успешной самопроверки модели через tools;
- повторяемые записи в SQLite должны использовать стабильные `operation_id`, чтобы повтор activity не создавал дубликаты.

## Проверка

Не считайте компиляцию достаточной проверкой оркестрации. Для изменений workflow, activities, реестра или LLM-адаптера проверьте реальные Temporal-вызовы:

1. Первая запись создаёт ревизию и возвращает `created`.
2. Та же запись возвращает `reused`, ту же ревизию и эквивалентный `Response`.
3. Проверьте количество строк в `parser_families` и `research_results`.
4. Для alias-analysis проверьте `coverage.bind`, повторное применение bindings в `verification.reuse`, accepted review и сохранение bindings в `parser_evidence.coverage_json`.
5. При использовании embeddings проверьте `semantic_embeddings`.
6. Для цикла исправлений проверьте, что следующий конструктор получил предыдущего кандидата и `VerificationReport`, а `repair_iteration` увеличился.
7. После проверки остановите созданные worker/Temporal и удалите временные БД, если они не нужны пользователю.

Автоматические тесты находятся в `tests/` и обязательны при изменении evaluation/workflow. Запускайте полный quality gate из раздела команд. Тесты Temporal используют test server и fake agent factory; внешняя LLM проверяется отдельным реальным сценарием. При изменении coverage добавляйте регрессионный сценарий, а не только unit-проверку компиляции.

## Стиль

- Следуйте существующим именам классов, activities и контрактов.
- Не добавляйте комментарии, повторяющие код. Документация по назначению файлов поддерживается в `README.md`.
- Не добавляйте зависимости без подтверждённой необходимости; после изменения зависимостей выполните `uv sync` и сохраните `uv.lock`.
- Ruff и `ruff format --check` обязаны быть зелёными. Mypy запускается со `strict=true` для `src` и `tests`, без `ignore_errors`; `py.typed` обязателен для пакета.
- Требуется 100% line и branch coverage исходного `src/parser_agent` через `pytest-cov`. Не используйте `pragma: no cover`, исключения или снижение `fail_under` ради статуса.
- Не меняйте основной проект `test_agent` из этого репозитория.
- Не создавайте Git-коммиты без явной просьбы пользователя.
