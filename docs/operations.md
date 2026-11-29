# Эксплуатация

## Запуск

```bash
uv sync
docker compose up -d
uv run parser-agent-worker
```

В другом терминале:

```bash
uv run parser-agent-run '<полная RAW-запись>'
```

Temporal UI: `http://localhost:8233`. Остановка локального сервера:

```bash
docker compose down
```

`compose.yaml` использует `temporalio/temporal:1.10.1` (Server 1.32.2, Web UI 2.56.4) и запускает `server start-dev`. SQLite находится в `/var/lib/temporal/parser-agent-temporal.db` на named volume `temporal-data`, поэтому история сохраняется при пересоздании контейнера. Healthcheck вызывает `temporal operator cluster health`.

UI 2.56.4 необходим для Chrome 158+: прежняя CSP `strict-dynamic` блокировала startup modules. Исправленная страница использует `script-src 'self'` и дополнительный inline hash. Не откатывайте образ на старый `temporalio/server:1.29.2` с UI 2.42.1. Если старая вкладка осталась открытой, после обновления выполните жёсткое обновление Ctrl+F5.

## Конфигурация

Начальная настройка: скопируйте `.env.example` в `.env` (`cp` в Git Bash или `Copy-Item` в PowerShell) и заполните модель. Шаблон содержит только placeholder-значения; `.env` не коммитится.

### Действующие настройки

| ENV | Использование |
|---|---|
| `TEMPORAL_ADDRESS` | Адрес клиента и worker, по умолчанию `127.0.0.1:7233`. |
| `TEMPORAL_NAMESPACE` | Namespace, по умолчанию `default`. |
| `PARSER_AGENT_TASK_QUEUE` | Общая очередь CLI/worker, по умолчанию `parser-agent`. |
| `PARSER_AGENT_DB` | SQLite реестра, по умолчанию `parser_agent.db`. |
| `PARSER_AI_MODEL` | ChatDeepSeek model. |
| `PARSER_AI_BASE_URL` | OpenAI-compatible base URL. |
| `PARSER_AI_API_KEY` | API key; обязателен для реального провайдера. |
| `EMBED_API_MODEL/BASE_URL/API_KEY` | Включают embeddings только при наличии всех трёх. |
| `PARSER_AGENT_ENABLE_WEB_SEARCH` | Web tools выключены по умолчанию; только явный opt-in. |
| `SEARXNG_BASE_URL` | При web opt-in включает собственный SearXNG и заменяет DDGS в наборе tools. |
| `SEARXNG_API_KEY` | Необязательный Bearer key для SearXNG; не логируется собственным middleware. |

### Таймауты и attempts

`PARSER_AI_TIMEOUT_SECONDS` задаёт HTTP timeout модели. `PARSER_AGENT_ACTIVITY_TIMEOUT_SECONDS` и `PARSER_AGENT_MAX_STAGE_ATTEMPTS` передаются в workflow через input args и применяются к activity timeout/retry; по умолчанию используются 180 секунд и 3 attempts. `StageRequest` содержит те же optional поля, поэтому старые stage JSON совместимы. На каждом model response attempt отправляется heartbeat с именем этапа и номером попытки, без RAW. Embeddings используют собственный timeout 120 секунд и max_retries=2.

## Composition root

`runtime.build_activities`:

1. создаёт `Registry(settings.database)`;
2. создаёт общий ChatDeepSeek либо принимает injected model;
3. создаёт activity objects с общим registry/model;
4. возвращает registry и список из 18 связанных activity-методов.

Worker получает workflows `[ParserAgentWorkflow, StageWorkflow]`, activities, ThreadPoolExecutor и `ActivityLoggingInterceptor`.

Один Registry использует одно SQLite connection с `check_same_thread=False`. Все публичные операции чтения/записи защищены `RLock`, поскольку sync activities могут выполняться в потоках. Перед вставкой нового parser cross-family check и INSERT выполняются в `BEGIN IMMEDIATE`, что сериализует конкурентные writers из разных connections и предотвращает одновременное сохранение конфликтующих Families.

## CLI

### Создание workflow

`execute`:

1. подключается с `pydantic_data_converter`;
2. создаёт id `parser-agent-<uuid4>`;
3. вызывает `start_workflow` с `RawObservation(raw=...)`;
4. сразу логирует `event=workflow_started` и id;
5. ожидает результат с прогрессом;
6. логирует completed/failed;
7. возвращает JSON, который `run_main` печатает в stdout.

### Прогресс

`wait_with_progress` параллельно держит task `handle.result()`. Каждые две секунды:

- вызывает query `ParserAgentWorkflow.progress` для полного запуска или `StageWorkflow.progress` для изолированного этапа;
- сравнивает состояние с предыдущим;
- логирует только изменения;
- проверяет завершение result task.

Каждый query ограничен двумя секундами. Первая ошибка/timeout query логируется только на DEBUG с traceback; ожидание результата продолжается. Это не отменяет сам workflow. При выходе незавершённая локальная task отменяется; это не отменяет Temporal workflow.

Быстрые этапы могут не попасть в отдельный CLI poll. Для гарантированного списка всех вызовов нужны worker logs или Temporal history.

## Логирование

Worker, полный run и isolated stage вызывают `logging.basicConfig(level=INFO)`. Формат:

```text
%(asctime)s %(levelname)s %(name)s %(message)s
```

### `parser_agent.cli`

- workflow started/completed/failed;
- текущий этап, completed_stages, decision, repair_iteration;
- worker started/stopped через тот же модуль CLI.

### `parser_agent.activity`

Interceptor пишет для каждой Temporal attempt:

- `event=started|completed|failed`;
- activity;
- workflow_id/run_id;
- attempt;
- duration_ms;
- только error type или стабильный StageError code/retryable при failed. Exception message, traceback и input payload в activity logs не выводятся.

### `parser_agent.tools`

Middleware пишет:

- `event=tool_started`;
- `event=tool_completed`;
- tool, status, duration_ms.

### `parser_agent.llm`

При невалидном финальном JSON пишется WARNING с stage, response attempt и max attempts.

### Что не логируется намеренно

- аргументы activities/tools;
- RAW и captures;
- содержимое ToolMessage;
- финальные ответы модели;
- API keys.

HTTP-клиенты и библиотеки могут иметь собственные INFO logs с URL/status. Сторонние библиотеки должны отдельно проверяться на предмет собственных сообщений с содержимым; interceptor сам exception payload не печатает.

Уровень и формат логов через ENV сейчас не настраиваются. Файлового или внешнего log exporter нет.

## Phoenix

Phoenix UI доступен на `127.0.0.1:6006`, OTLP export использует HTTP `/v1/traces` и batch processing. Named volume `phoenix-data` сохраняет локальную SQLite. `PHOENIX_ENABLED=false` отключает tracing; проект по умолчанию `parser-agent`.

Используются ручные CHAIN/LLM/TOOL spans с полными inputs/outputs, включая RAW. Явные credentials маскируются, но содержимое остаётся чувствительным. Token attributes описаны в [phoenix.md](phoenix.md). Для production нужны TLS, auth, content policy и закреплённая версия образа; Compose `latest` предназначен только для локальной разработки.

## Лимиты разбора

- RAW: не более 1_000_000 UTF-8 bytes; превышение отклоняется до первого LLM-вызова в `ParserAgentWorkflow.run` и `interpretation.run` с non-retryable `input_too_large`;
- Grok layers/pipeline stages: не более 8;
- JSON/XML nesting depth: не более 16;
- output fields JSON: не более 1024;
- Grok expansion: не более 100000 символов до compile;
- regex fullmatch: timeout 1 секунда.

Это детерминированные ограничения против payload explosion, чрезмерной вложенности и ReDoS. Превышение возвращает явную ошибку, а не fallback/catch-all.

## Retry и лимиты

| Механизм | Когда срабатывает | Лимит | Получает новые замечания? |
|---|---|---|---|
| Temporal activity retry | Исключение, сетевой/инфраструктурный сбой | 3 attempts; non-retryable ApplicationError не повторяется | Нет, те же аргументы |
| ReAct tool loop | Модель вызывает tools и исправляет работу | 30 steps; 12 для focused review | Да, ToolMessage |
| Финальный JSON correction | ValidationError/нет AI text | 3 финальных ответа | Да, ValidationError в HumanMessage |
| Parser repair | Verification/review rejection | 3 repair iterations | Да, отчёты направляются владельцу |
| Общий model budget | Каждый model activity invocation | 8 на workflow | Зависит от этапа |
| Embedding client retry | Внутри OpenAI client | 2 retries | Нет |

Если третий кандидат не прошёл проверку, workflow завершается StageFailure. Сохранение такого кандидата запрещено также в revision.run.

## SQLite

### `parser_families`

Ключ `(family_id, revision)`. `revision_id` содержит content hash и отдельный unique index. Для записей до миграции колонка остаётся NULL, а hash вычисляется при чтении без backfill. JSON-колонки:

- parser_json;
- specification_json;
- record_schema_json;
- evidence_json;
- family_description_json;
- parser_description_json;
- verification_json.

`created_at` заполняется SQLite CURRENT_TIMESTAMP.

### `grok_patterns`

Глобальный реестр атомов: primary key name, definition, description, positive_examples_json, negative_examples_json, created_at. Используется для переиспользования, проверки зависимостей/конфликтов и семантического поиска.

### `parser_evidence`

Каждое принятое создание/reuse: family_id, parser_revision, raw_hash, полный raw, research_id, VerificationReport в coverage_json и created_at. Primary key `(family_id, parser_revision, raw_hash)` предотвращает дубли. Старая ревизия не мутирует. Полный ledger остаётся доступен для аудита, но `registry.baseline` ограничивает выборку 100 равномерно распределёнными evidence, включая первую и последнюю записи, чтобы не превышать Temporal payload limit.

### `research_results`

- auto increment id;
- unique nullable operation_id;
- response_json;
- created_at.

### `feedback`

- auto increment id;
- unique nullable operation_id;
- stage/category/summary;
- evidence_json;
- status, по умолчанию `open`;
- created_at.

Поля `blocking` tool и `resolution` workflow в текущей таблице не хранятся.

### `semantic_embeddings`

- entity_id primary key;
- model_name;
- content и content_hash;
- vector_json.

### Идемпотентность

- Ревизия: primary key + сравнение полного сериализованного содержимого.
- Research: `<workflow_run_id>:research`.
- Unknown feedback: `<workflow_run_id>:feedback`.
- Model feedback: SHA-256 workflow run/activity/category/summary.

## CI

`.github/workflows/test.yml` запускает на Ubuntu с Python 3.12 для push и pull request: `uv sync`, compileall для `src tests`, `ruff check`, `ruff format --check`, строгий `mypy` и `pytest` с line+branch coverage. Локально используйте те же команды:

```bash
uv sync
uv run python -m compileall -q src tests
uv run ruff check src tests
uv run ruff format --check src tests
uv run mypy
uv run pytest -q --cov=src/parser_agent --cov-branch --cov-report=term-missing
```

Mypy настроен со `strict=true` для исходников и тестов, без `ignore_errors`; пакет содержит `py.typed`. `coverage.report.fail_under=100`, `branch=true`; снижение порога и исключение непокрытых строк не допускаются. Текущий набор: 345 тестов, 100% line и branch coverage.

## Текущие эксплуатационные ограничения

- Нет команды получения статуса по уже существующему workflow id вне исходного CLI процесса.
- Нет pause/resume, ручного approve и выбора произвольного этапа через собственный API.
- Нет heartbeat с детализацией внутри длительного ReAct этапа; Temporal видит activity как единый вызов, хотя worker logs показывают tools.
- Автоматические тесты находятся в `tests/` и запускаются `uv run pytest -q`; внешняя LLM проверяется отдельно.
- SQLite подходит локальному worker, но не является распределённым production storage.
- Сохранение ревизии и embeddings не образуют одну транзакцию; повтор unchanged-плана повторяет ensure и может восстановить индекс.
- Семантический поиск читает все ревизии и не имеет score threshold/лимита результата.
