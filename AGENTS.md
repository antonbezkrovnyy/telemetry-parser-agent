# AGENTS.md

## Назначение

Репозиторий содержит отдельный поэтапный агент исследования телеметрии. Temporal отвечает за длительную оркестрацию, повторы activities и восстановление; LangChain — за вызовы модели; Pydantic — за контракты; SQLite — за реестр ревизий.

Краткое описание запуска, наблюдения, ошибок и ответственности каждого файла находится в `README.md`. Подробный комплект начинается с `docs/README.md`: архитектура, контракты, каталог tools, parsing, operations и отдельная страница каждого этапа. При добавлении, удалении, переименовании или изменении назначения файла обновляйте таблицы в `README.md` и соответствующие страницы `docs/`. Промпты, лимиты, inputs/outputs и наборы tools в документации должны совпадать с кодом.

## Основные команды

```bash
uv sync
uv run python -m compileall -q src
uv run parser-agent-run --help
uv run parser-agent-stage --help
uv run pytest -q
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
- Набор tools выдаётся через `tools_for_stage` отдельно для interpretation/specification/construction/coverage/review. Новый инструмент должен иметь типизированные аргументы, понятное назначение и логирование без аргументов/raw.
- LangChain ограничен 30 шагами на модельный этап и 12 на focused review; невалидный финальный JSON имеет три попытки. GraphRecursionError преобразуется в non-retryable ApplicationError. Не делайте эти контуры бесконечными и не выдавайте reviewer открытые search/web tools.
- Не обходите проверку кандидата и не сохраняйте `verification.ok=false` как обычную ревизию.
- `matched` и сохранение требуют исполнения, output contract, observed coverage и independent review. Пустой residual не доказывает полноту.
- При разных analysis/parser именах `coverage.bind` только предлагает CoverageBinding; runner проверяет exact/contains/decomposes по materialized record. Нельзя принимать binding по одному совпадающему value, повторно использовать одно record field, закрывать required mismatch или терять bindings при verification.reuse.
- После rejected alias reuse, если bound observed_name отсутствует в старой schema, specification.run выполняется до первого construction с previous_specification и review. Не создавайте поздний отдельный alignment repair после construction.
- Workflow передаёт CoverageReport выбранного baseline в verification.run нового candidate, включая repair iterations. Evaluate отбрасывает bindings с target fields вне новой schema; это не должно обходить direct coverage или оставшиеся relation checks.
- LLM не вычисляет offsets. На первом этапе runner вызывает string search после ответа; модель не вызывает locate_value. Повторные вхождения отмечаются на ObservedValue, без произвольного выбора.
- `interpretation.run` имеет только `probe_format` и `report_feedback`. Запрещены Grok/try_parse/registry/web/current_time; первый этап должен завершать evidence analysis без открытого исследования.
- RecordField.name и ObservedValue.proposed_name обязаны быть capture-safe `[A-Za-z_][A-Za-z0-9_]*`. Не используйте dotted taxonomy/@field в parser; это ответственность последующего mapping.
- Envelope/payload не управляют extend_layer. Окончательный kind определяет `decision.classify` по фактическому diff baseline и кандидата.
- Для одного успешно исполненного кандидата с доказанным coverage и только required_output_contract_mismatch decision.run выбирает new_variant с baseline даже при unrelated uncertainties. Другие coverage errors не обходят unknown.
- Parser-агент извлекает наблюдаемый синтаксис, а не нормализует семантику. Не добавлять derived fields, arithmetic relations или semantic consistency gates как acceptance requirements.
- FamilyDescription описывает стабильный класс события; текущие dynamic IP/ports/timestamps/counters в него не копируются.
- Каждое принятое создание/reuse записывается в `parser_evidence`; старая ревизия не мутирует.
- Reviewer не имеет save tools и не может принять кандидата при verification failure. Historical baseline observations предназначены для регрессии и могут отличаться от текущего RAW; это не defect. Только confidence=observed required/optional values участвуют в deterministic coverage.
- `ParserAgentWorkflow` объявлен с `failure_exception_types=[StageFailure]`: исчерпание лимитов обязано завершать workflow, а не бесконечно повторять workflow task. Activity interceptor переводит StageFailure в ApplicationError с StageError details и non_retryable=not retryable.
- Не печатайте exception messages/tracebacks с input payload в activity logs. Только тип или стабильный код ошибки.
- Embedding search фильтрует model_name и требует одинаковую размерность vectors. Grok expansion ограничен 100000 символов до compile.
- Temporal ports публикуются только на 127.0.0.1. Web tools выключены по умолчанию через PARSER_AGENT_ENABLE_WEB_SEARCH=false; сниппеты всегда untrusted, RAW/observed values в web query не отправляются.
- При web opt-in и SEARXNG_BASE_URL модель получает только searxng_search, а DDGS не добавляется. Endpoint берётся только из конфигурации, не из аргументов модели; TLS verification не отключается.
- Phoenix использует ручные CHAIN/LLM/TOOL spans и полные activity/agent/model/tool inputs/outputs, включая RAW. Не включайте auto-instrumentation. Явные credentials и Bearer values маскируются рекурсивно; произвольные секреты внутри RAW этим не гарантированно обнаруживаются. Phoenix должен оставаться в контролируемом private/local контуре.
- Token counts берутся только из фактических usage metadata; отсутствие usage не является нулём и не оценивается.
- Каждый model response должен получать LLM-span; callback должен закрывать span и при ошибках. Token usage logging/Phoenix не должен менять контракт результата этапа.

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

- activity: до трёх попыток, `start_to_close_timeout` 180 секунд;
- повтор activity использует те же входы и не является возвратом на предыдущий этап;
- `verification.ok=false` возвращает предыдущего кандидата и `VerificationReport` в `construction.run`;
- разрешены три repair iterations construction/verification/review и не более восьми model activity invocations на workflow, включая coverage.bind; после исчерпания ревизия не сохраняется;
- issues направляются владельцу: analysis, specification или parser; deterministic specification coverage issues не отправляются в бесполезный parser-only цикл;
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

Автоматические тесты находятся в `tests/` и обязательны при изменении evaluation/workflow. Запускайте `uv run pytest -q`. Тесты Temporal используют test server и fake agent factory; внешняя LLM проверяется отдельным реальным сценарием. При изменении coverage добавляйте регрессионный сценарий, а не только unit-проверку компиляции.

## Стиль

- Следуйте существующим именам классов, activities и контрактов.
- Не добавляйте комментарии, повторяющие код. Документация по назначению файлов поддерживается в `README.md`.
- Не добавляйте зависимости без подтверждённой необходимости; после изменения зависимостей выполните `uv sync` и сохраните `uv.lock`.
- Не меняйте основной проект `test_agent` из этого репозитория.
- Не создавайте Git-коммиты без явной просьбы пользователя.
