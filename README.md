# Telemetry Parser Agent

Поэтапный parser-агент на Temporal и LangChain ReAct. Система анализирует RAW, ищет существующие ревизии, проверяет покрытие наблюдаемых значений, строит Grok/pipeline, выполняет независимый review и сохраняет ревизии и evidence в SQLite.

## Лицензия

Проприетарный проект. Все права принадлежат Anton Bezkrovnyy. Использование, копирование, изменение, распространение и коммерческая или некоммерческая эксплуатация разрешены только по отдельной письменной платной лицензии. Доступ к исходному коду не предоставляет права его использования. Условия: [LICENSE](LICENSE).

**[Полная документация](docs/README.md)**. Отдельно см. [архитектуру](docs/architecture.md), [контракты](docs/contracts.md), [tools](docs/tools.md), [каждый этап](docs/README.md#этапы), [operations](docs/operations.md), [аудит переноса](docs/migration-audit.md) и [реальную ASA-цепочку с объяснением всех полей](docs/example-asa.md).

## Ключевые гарантии

- `residual=""` недостаточно для reuse: проверяются observed values и output contract.
- Verification отклоняет opaque analysis без trust anchors, broad captures без observed роли и терминальные значения с вложенной структурой >25% RAW.
- Каждый stable identifier проходит positive/negative execution probe; parser обязан зависеть от anchor, а Family dispatch — содержать его или наблюдаемое constrained value.
- Разные имена analysis/parser не запрещают reuse: `coverage.bind` предлагает semantic bindings, а код проверяет фактические record values; reviewer перепроверяет смысл.
- LLM не вычисляет offsets; их получает детерминированный поиск и regex execution.
- Каждый capture имеет абсолютные character и UTF-8 byte spans с layer provenance; verification проверяет missing spans, bounds и overlaps.
- JSON поддерживает nested objects/arrays, duplicate/depth checks, capture-safe flatten и явный fields mapping; JSON→JSON pipelines сохраняют offsets через составные escape maps.
- XML поддерживает attributes/leaf text, CDATA, comments, entities и fields mapping; DTD/ENTITY запрещены, nested XML сохраняет provenance.
- LEEF v1/v2 поддерживает tab/caret/hex delimiters и escaped extension values; CEE поддерживает JSON Event, flat records и `@cee:` prefix с точными spans.
- Syslog RFC3164/RFC5424 envelopes поддерживают optional app/year, PID, NILVALUE, BOM и structured data escapes с вложенными JSON/XML/KV pipelines.
- Base64/percent decode stages проверяют UTF-8 и сохраняют codepoint→encoded group maps; все 100 пар форматов покрыты deterministic tests.
- Имена parser-полей capture-safe: `[A-Za-z_][A-Za-z0-9_]*`; dotted taxonomy и `@field` запрещены до отдельного mapping.
- Reuse и новый кандидат проходят отдельный reviewer ReAct-агент.
- `extend_layer/new_variant` определяются фактическим diff с baseline после проверки.
- Required-output изменение на доказанном grammar направляется в new_variant с baseline, а не блокируется unrelated uncertainty.
- Parser извлекает наблюдаемый синтаксис без derived fields и arithmetic/semantic acceptance gates; FamilyDescription не содержит instance-specific dynamic values.
- Исправления направляются в analysis, specification или construction по владельцу ошибки.
- Family сохраняет workflow, а не модель.
- `revision_id` — SHA-256 canonical parser/specification/schema/descriptions; одинаковый content дедуплицируется даже при гонке workflow, evidence объединяется без перезаписи ревизии.
- Перед сохранением parser исполняется на start/middle/end evidence чужих Families; совпадение отклоняется в той же `BEGIN IMMEDIATE` транзакции.
- Каждое успешное применение записывается в `parser_evidence` без изменения старой ревизии; baseline ограничен 100 равномерно распределёнными evidence из всей истории Family при полном ledger для аудита.
- Grok registry хранит полные определения, описания, examples и отдельные embeddings.

## Полный запуск с нуля

Требуются Git, `uv`, Python 3.11+ и Docker с Compose. Нужен OpenAI-compatible API модели. Embeddings API необязателен.

### 1. Клонирование и зависимости

```bash
git clone https://github.com/antonbezkrovnyy/telemetry-parser-agent.git
cd telemetry-parser-agent
uv sync
```

### 2. Конфигурация

Скопируйте безопасный шаблон `.env.example` в `.env`.

Git Bash / Linux / macOS:

```bash
cp .env.example .env
```

PowerShell:

```powershell
Copy-Item .env.example .env
```

Заполните в `.env` минимум:

- `PARSER_AI_MODEL`;
- `PARSER_AI_BASE_URL`;
- `PARSER_AI_API_KEY`.

Для embeddings раскомментируйте все три `EMBED_API_*`. Если они не заданы, используется лексический fallback. `.env` находится в `.gitignore` и не должен отправляться в Git. В `.env.example` нет реальных ключей или рабочих endpoint.

### 3. Проверка установки

```bash
uv run python -m compileall -q src tests
uv run pytest -q
```

### 4. Temporal и worker

```bash
docker compose up -d
uv run parser-agent-worker
```

Worker должен оставаться запущенным. Temporal UI: **http://127.0.0.1:8233/namespaces/default/workflows**.

### 5. Полный workflow

В другом терминале из корня репозитория:

```bash
uv run parser-agent-run '<полная RAW-запись>'
```

CLI сразу логирует workflow id, затем текущий этап, завершённые этапы, decision и repair iteration. Worker логирует старт/завершение/ошибку каждой activity, попытку и длительность. Tool middleware логирует имя/status/duration без аргументов и RAW.

### 6. Запуск одного этапа

Первый этап с настоящей моделью:

```bash
uv run parser-agent-stage interpretation.run \
  --input examples/stages/interpretation.json \
  --output output/interpretation.json
```

Детерминированный этап без LLM:

```bash
uv run parser-agent-stage decision.run \
  --input examples/stages/decision.json \
  --output output/decision.json
```

Все 19 activities доступны через `StageWorkflow`. Input — JSON-объект с именами аргументов; output — чистый JSON результата, пригодный для входа следующего этапа. При ошибке существующий output не перезаписывается. Полное руководство: [docs/stage-runner.md](docs/stage-runner.md).

### 7. Остановка

Остановите worker через Ctrl+C, затем:

```bash
docker compose down
```

## Workflow

```text
interpretation → search → execution → coverage.bind* → decision
                                                      ├─ unknown → acceptance.unknown
                                                      ├─ reuse → verification.reuse → review → acceptance.reuse
                                                      ├─ research → research.run (baseline + proposal)
                                                      └─ изменение → baseline → specification → construction
                                                                           → verification → review
                                                                           → classify diff → revision → save → create

* Только для успешно исполненного и валидного кандидата с coverage issues.
```

Verification/review могут вернуть работу в analysis, specification или construction. Максимум три repair iterations и восемь модельных invocations на workflow. Temporal отдельно применяет три attempts на activity.

## Наборы tools

| Этап | Назначение и tools |
|---|---|
| Analysis (2) | Только необязательный `probe_format` и `report_feedback`; offsets вычисляет runner после ответа модели. |
| Coverage binding (8) | Только focused read/execute tools для одного кандидата; без web, поиска и сохранения. |
| Specification (13 по умолчанию, 14 с web) | Focused format/Grok reads и feedback; без registry-wide Family tools; web только opt-in. |
| Research (15) | Focused ReAct fallback: только заданные candidates, компактный `get_parser_baseline` и execute/validate/evaluate; без registry-wide search, web и save. |
| Construction (18 по умолчанию, 19 с web) | Все Grok/pipeline execute/validate/evaluate, focused Grok/feedback reads, `save_grok_pattern`; без registry-wide Family tools. |
| Review (11) | `locate_value`, три точных read tools и все execute/evaluate tools; без поиска, web и сохранения. |

Полные сигнатуры и матрица доступа: [docs/tools.md](docs/tools.md).

## Конфигурация

`.env` не коммитится. Основные переменные:

- `PARSER_AI_MODEL`, `PARSER_AI_BASE_URL`, `PARSER_AI_API_KEY`;
- `TEMPORAL_ADDRESS`, `TEMPORAL_NAMESPACE`, `PARSER_AGENT_TASK_QUEUE`;
- `PARSER_AGENT_DB`;
- `EMBED_API_MODEL`, `EMBED_API_BASE_URL`, `EMBED_API_KEY`.

Модель создаётся как streaming ChatDeepSeek с temperature=0 и отключённым HTTP timeout. Embeddings включаются только при всех трёх `EMBED_API_*`; иначе используется лексический fallback.

`PARSER_AI_TIMEOUT_SECONDS` задаёт HTTP timeout модели. `PARSER_AGENT_ACTIVITY_TIMEOUT_SECONDS` и `PARSER_AGENT_MAX_STAGE_ATTEMPTS` передаются в workflow через input args и применяются к activity timeout/retry; значения по умолчанию — 180 секунд и 3 attempts. Heartbeat отправляется на каждом model response attempt.

## Безопасность и отказоустойчивость

- `StageFailure` в workflow является terminal failure, а не бесконечно повторяемой workflow task.
- Non-retryable activities не повторяются; StageError передаётся в ApplicationError details.
- Temporal слушает только `127.0.0.1`; history содержит RAW и не должен публиковаться без защиты.
- Web search выключен по умолчанию, сниппеты недоверенные, RAW/observed values отправлять запрещено.
- При opt-in `SEARXNG_BASE_URL` включает собственный SearXNG как единственный web provider; DDGS не добавляется.
- Activity logs не содержат exception payload/traceback; только тип/код ошибки.
- Embedding search привязан к текущей модели и проверяет dimension.
- Grok expansion ограничен до 100000 символов до компиляции.
- CI запускает compileall, Ruff lint/format, строгий mypy и pytest со 100% line+branch coverage для push/pull request.
- Phoenix на `127.0.0.1:6006` содержит полные activity/agent/LLM/tool inputs/outputs и фактические tokens. RAW является чувствительным содержимым; явные credentials маскируются. См. [docs/phoenix.md](docs/phoenix.md).

## Проверка

```bash
uv sync
uv run python -m compileall -q src tests
uv run ruff check src tests
uv run ruff format --check src tests
uv run mypy
uv run pytest -q --cov=src/parser_agent --cov-branch --cov-report=term-missing
```

Mypy использует `strict=true` для исходников и тестов без `ignore_errors`; пакет содержит `py.typed`. `coverage.report.fail_under=100`, `branch=true`; снижение порога и исключение непокрытых строк запрещены. Текущий набор: **345 тестов, 100% line и 100% branch coverage**.

Регрессионный набор включает реальные Temporal test-server workflows и детерминированные проверки:

- catch-all не может повторно использоваться при непокрытых полях, opaque analysis, broad capture без роли или structured terminal value;
- маленький explicit free-text допустим; nested JSON/IP:port probes детерминированы;
- reviewer отклоняет неполный reuse и отправляет в analysis;
- полный ASA создаёт новую ревизию;
- reuse с другими IP/ports дополняет evidence ledger;
- semantic alias проходит coverage.bind + verification.reuse + review; value/required mismatch отклоняются;
- contains/decomposes требуют фактических компонентов; одинаковые repeated values не доказывают несколько полей;
- rejected alias reuse выравнивает specification до первого construction и сохраняет budget на финальный review;
- неоднозначные несовпадения направляются в ReAct `research.run` без static-token/highest-score эвристик; proposal проходит baseline/RAW validation и обычные verification/review;
- одиночное `raw_message` канонизируется в `raw` без duplicate-переименования;
- canonical revision_id не зависит от evidence/verification; concurrent save дедуплицируется, legacy NULL не backfill-ится;
- nested spans сохраняют character/UTF-8 offsets и layer; missing/duplicate/partial overlap отклоняются, parent containment допустим;
- inherited bindings применяются в verification нового candidate; `<132>` → `132` не требует отказа от нормализации;
- required-output conflict создаёт новую variant-ревизию с baseline regression, несмотря на unrelated uncertainty;
- TCP/UDP → ICMP проходит regression и классифицируется `extend_layer`;
- schema change → `new_variant`;
- optional-поле доказывается хотя бы одним observation, но не требуется в каждом RAW;
- static equals материализуется;
- offsets вычисляются детерминированно.

## Ответственность Python-файлов

| Файл | Назначение |
|---|---|
| `src/parser_agent/__init__.py` | Публичные workflow и основные контракты. |
| `src/parser_agent/cli.py` | Worker/CLI entrypoints, workflow id, live progress и итоговый JSON. |
| `src/parser_agent/config.py` | Загрузка `.env` в Settings. |
| `src/parser_agent/contracts.py` | Все Pydantic-контракты, включая evidence, coverage, review и progress. |
| `src/parser_agent/errors.py` | `StageFailure` и типизированный StageError. |
| `src/parser_agent/workflow.py` | Temporal graph, reuse review, repair routing, лимиты и persistence sequence. |
| `src/parser_agent/stage_workflow.py` | Изолированный запуск одной activity с progress query и terminal validation errors. |
| `src/parser_agent/stage_definitions.py` | Whitelist, имена/типы аргументов, defaults, TypeAdapter validation и result serialization для всех этапов. |
| `src/parser_agent/runtime.py` | Composition root модели, Registry и всех activity-методов. |
| `src/parser_agent/llm.py` | Native ReAct runner, recursion/final-response limits, Pydantic и semantic validators. |
| `src/parser_agent/tools.py` | Все tools, наборы по этапам, middleware ошибок и tool logging. |
| `src/parser_agent/evaluation.py` | Offsets, coverage, materialized record, contract invariants, execution, regression и diff. |
| `src/parser_agent/registry.py` | SQLite, Grok/Family registry, content-hash dedup, idempotency, feedback и evidence ledger. |
| `src/parser_agent/revisions.py` | Canonical content serialization и SHA-256 revision_id. |
| `src/parser_agent/provenance.py` | Capture spans, nested character/UTF-8 offsets и overlap validation. |
| `src/parser_agent/indexing.py` | Grok/Family/parser embeddings, semantic и lexical search. |
| `src/parser_agent/observability.py` | Logging setup и Temporal activity interceptor. |
| `src/parser_agent/phoenix.py` | Phoenix setup, полные CHAIN/LLM/TOOL inputs/outputs, token counts и credential redaction. |
| `src/parser_agent/activities/__init__.py` | Экспорт activity classes. |
| `activities/interpretation.py` | Evidence analysis и подтверждение observed values. |
| `activities/search.py` | Candidate search и fallback. |
| `activities/execution.py` | Фактическое исполнение и прямой name/value coverage существующих кандидатов. |
| `activities/coverage.py` | Модельный CoverageBindingPlan для одного кандидата, focused tools и детерминированная проверка bindings. |
| `activities/decision.py` | Предварительное решение, research fallback, перевод rejected reuse и финальная diff-классификация. |
| `activities/research.py` | ReAct baseline research, ResearchProposal, baseline/RAW validation и unknown fallback. |
| `activities/specification.py` | Semantic/output specification и её semantic validation. |
| `activities/construction.py` | ReAct-конструирование и самопроверка кандидата. |
| `activities/verification.py` | Детерминированная проверка нового кандидата и reuse. |
| `activities/review.py` | Независимый ReAct review нового кандидата/reuse. |
| `activities/revision.py` | Стабильный family id, revision и RevisionPlan. |
| `activities/registry.py` | Baseline и сохранение ревизии. |
| `activities/acceptance.py` | Created/reused/unknown, research results и evidence ledger. |
| `src/parser_agent/parsing/__init__.py` | Пакет исполнителей без собственной логики. |
| `src/parser_agent/parsing/grok.py` | Grok compile/execute/layers/examples/schema/constraints. |
| `src/parser_agent/parsing/pipeline.py` | Grok/JSON/CEF/CSV/KV pipeline, nested sources, transforms и probes. |
| `src/parser_agent/parsing/json_codec.py` | Span-aware JSON parser, flatten/fields mapping, duplicate/depth checks и escape maps. |
| `src/parser_agent/parsing/xml_codec.py` | Expat XML parser, attributes/leaf text, CDATA/entities, DTD rejection и provenance. |
| `src/parser_agent/parsing/leef.py` | LEEF v1/v2 headers, custom/hex delimiters и extension spans. |
| `src/parser_agent/parsing/cee.py` | CEE JSON Event/flat records, `@cee:` prefix и identity checks. |
| `src/parser_agent/parsing/syslog.py` | RFC3164/RFC5424 envelopes, optional app/year/PID, BOM, structured data и SD escape maps. |
| `src/parser_agent/parsing/transforms.py` | Base64/percent decoding, UTF-8 validation и codepoint→encoded group maps. |
| `src/parser_agent/limits.py` | Общие лимиты RAW bytes, stages, depth и output fields. |
| `src/parser_agent/py.typed` | Маркер типизированного пакета для mypy и внешних потребителей. |
| `tests/test_evaluation.py` | Diff, ICMP regression, optional/static fields и offsets. |
| `tests/test_workflow.py` | Temporal false-reuse/review/evidence scenarios. |
| `tests/test_stage_workflow.py` | Изолированные StageWorkflow, whitelist, input validation и JSON output files. |
| `tests/test_phoenix.py` | Token usage, missing usage, полный content и credential redaction на in-memory OTel exporter. |
| `tests/test_revisions.py` | Canonical revision_id, content dedup, evidence merge, legacy schema, SQLite races и cross-family negatives. |
| `tests/test_provenance.py` | Nested Grok/pipeline spans, Unicode/UTF-8, CEF/CSV/KV escaping и overlap negatives. |
| `tests/test_json_codec.py` | JSON flatten/select, Unicode, malformed/depth/size и single/double escaped nested pipelines. |
| `tests/test_xml_codec.py` | XML attributes/text, entities, CDATA, DTD/malformed/depth и nested XML/JSON pipelines. |
| `tests/test_leef_cee.py` | LEEF tab/caret/hex delimiters и CEE Event/flat/prefix/nested JSON. |
| `tests/test_syslog.py` | RFC3164/RFC5424 envelopes, NILVALUE/BOM, SD escapes и nested JSON/XML pipelines. |
| `tests/test_transforms.py` | Base64/percent decoding, UTF-8, double percent и матрица 100 совместимых пар. |
| `tests/test_activity_edges.py` | Activities, validators, specification/verification contracts и decision branches. |
| `tests/test_evaluation_edges.py` | Coverage bindings, materialization, baseline regression и diff edges. |
| `tests/test_indexing_edges.py` | Embedding dedup, lexical/semantic search и provider failures. |
| `tests/test_llm_edges.py` | Model retries, semantic validation, malformed responses и trace output. |
| `tests/test_phoenix_edges.py` | Phoenix provider lifecycle, metadata, callbacks и token fallback. |
| `tests/test_observability_edges.py` | Activity interceptor success/error/StageFailure paths. |
| `tests/test_cli_edges.py` | Worker, progress queries, cancellation, CLI entrypoints и output files. |
| `tests/test_tools_edges.py` | Tools, web providers, registry wrappers, feedback и SQLite race cases. |
| `tests/test_parsing_edges.py` | Transforms, LEEF, syslog и provenance negative cases. |
| `tests/test_codec_edges.py` | JSON/XML malformed input, escapes, limits и attribute errors. |
| `tests/test_grok_edges.py` | Grok compile/layers/schema/constraints и baseline edges. |
| `tests/test_pipeline_edges.py` | Pipeline params, quoting, collisions, source errors и probes. |
| `tests/test_workflow_edges.py` | Workflow repair, reuse, terminal и acceptance branches без внешних сервисов. |
| `tests/test_remaining_edges.py` | Дополнительные partial branches и self-contained quality fixtures. |
| `tests/test_hardening_edges.py` | Ранний input-size guard, non-ASCII percent provenance и атомарный cross-family snapshot re-check. |
| `tests/test_binding_edges.py` | Top-k coverage.bind и удаление inherited binding по observed_name. |
| `tests/test_configuration_edges.py` | Workflow/StageWorkflow timeout/attempts, HTTP timeout и heartbeat. |

При изменении назначения файла обновляйте эту таблицу и соответствующие документы в `docs/`.
