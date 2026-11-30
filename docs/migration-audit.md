# Аудит переноса исходного parser-агента

Сравнение относится к исходным `agent.py`, `tools.py`, `storage.py`, `semantic.py`, `validation.py`, `prompts.py` и новому Temporal-репозиторию. Это снимок после восстановления Grok registry и связанных проверок.

## Полностью сохранено или восстановлено

| Возможность исходника | Текущая реализация |
|---|---|
| ReAct с native tool calls | `create_agent` на интерпретации, спецификации и конструировании. |
| Тот же ChatDeepSeek | `streaming=True`, temperature=0, отключённый HTTP timeout, native tools. |
| Логирование tool calls | Middleware пишет имя/status/duration; дополнительно есть activity и CLI progress logs. |
| Middleware ошибок tools | ValidationError и другие исключения возвращаются модели как ToolMessage. |
| `current_time`, веб-поиск | Перенесены. |
| `probe_format`, `try_parse` | Перенесены с теми же CEF/CSV/KV/Grok исполнителями. |
| Grok execute/validate/evaluate | Перенесены для слоёв, схемы, constraints, observations и baseline. |
| Pipeline execute/validate/evaluate | Перенесены. |
| Глобальный Grok registry | Восстановлены таблица, полные описания, examples, dependencies, save/get/search. |
| Семантический Grok поиск | Восстановлен отдельный `grok:<name>` index; без провайдера есть lexical fallback. |
| Проверка Grok examples | `save_grok_pattern` и независимая verification вызывают `validate_patterns`. |
| Глобальные конфликты Grok | Verification и registry.save проверяют definition; явный save контролирует полную глобальную запись. |
| Поиск Family | Сохранён semantic search и fallback на последние ревизии. |
| Отдельный поиск parser revisions | Восстановлен `parser:<family>@<revision>` index и `semantic_search_parsers`. |
| `list/get_parser_family` | Перенесены; запись дополнительно содержит полную спецификацию. |
| `get_parser_research` | Теперь читает сохранённую спецификацию напрямую, без поиска по всем research results. |
| Family/Parser descriptions | Шесть полей каждого описания сохраняются и индексируются. |
| Feedback report/list/get | Восстановлены `report_feedback`, `list_open_feedback`, `get_feedback`. |
| Dynamic source validation | Проверяется в specification runner и повторно в independent verification. |
| Исполнение на исходном RAW | Обязательное первое Observation и независимая verification. |
| Регрессия baseline | Сохранена для extend/new_variant. |
| Результаты исследований | Сохраняются с idempotency operation_id. |

## Намеренно изменено архитектурно

### Сохранение Family

Исходник разрешал модели вызывать `save_parser_family` и `save_pipeline_family`. Новый агент не даёт модели этих tools. Вместо этого:

```text
ParserCandidate → verification.run → revision.run → registry.save → acceptance.create
```

Это не потерянная возможность, а перенос ответственности в контролируемый workflow. `save_grok_pattern` при этом доступен конструктору, а registry.save дополнительно синхронизирует отсутствующие глобальные паттерны.

### Проверка сохранения

Исходный `check_response` после модели сканировал все Families и сравнивал Response с уже сохранённой записью. Новый workflow не сканирует реестр после ответа модели: Typed RevisionPlan сохраняется самим orchestrator, а acceptance получает фактический StoredRevision.content.

### Разделение этапов

Исходный общий набор TOOLS был доступен одному parser-агенту. Теперь действуют наборы 2/18/23 tools для interpretation/specification/construction, 8 для coverage binding и 11 для independent review. Поиск и исполнение существующих кандидатов дополнительно выполняются детерминированными Temporal activities, даже если модель не сделала соответствующий вызов.

### Повторы

Исходный runner мог неограниченно продолжать invalid response/check_response. Теперь есть лимиты:

- 30 ReAct steps;
- три финальных ответа;
- три кандидата на independent verification;
- три Temporal attempts на activity.

### Логи

Исходник мог печатать аргументы и полные Tool results. Новые технические логи намеренно не содержат RAW, аргументы, captures, ответы модели и секреты. Полные данные доступны через Temporal history с соответствующим контролем доступа.

## Не перенесено полностью

### 1. Миграция существующих данных

Схемы восстановлены, но содержимое исходной SQLite не импортируется автоматически. Новый `PARSER_AGENT_DB` начинается пустым, пока не будут сохранены новые паттерны/Families. Старые embeddings также не мигрируются из `semantic_embeddings_v2` в новую таблицу.

Если нужен перенос накопленного реестра, требуется отдельная миграция с отображением старых колонок в новые `parser_json`, `specification_json` и генерацией отсутствующей SemanticSpecification из старых research results.

### 2. Полный feedback lifecycle

В исходнике есть:

- dedup_key и объединение повторных проявлений между запусками;
- occurrences;
- family/parser/normalization/mapping references;
- field, details, needed, blocking;
- resolved/accepted_uncertainty, resolution и timestamps;
- `resolve_recovered` после успешной корректировки runner.

В новой версии feedback проще: operation_id обеспечивает идемпотентность внутри run, есть open status, evidence и чтение, но нет полного вышеописанного lifecycle. `blocking` принимается tool и возвращается в ответе, но не хранится в SQLite.

### 3. Интерактивный диалог

Исходный CLI после одной записи мог продолжать читать RAW в цикле. Новый CLI обрабатывает одну запись на вызов и завершается. Это не мешает Temporal workflow, но интерактивный режим не перенесён.

### 4. Batch research

Batch prompts, группировка samples, ResearchBatchResponse и проверка назначения sample_ids не перенесены. Это соответствует более раннему решению не включать пакетную подготовку в текущий агент.

### 5. MP TEXT и другие специализированные агенты

`kind=mp_text`, native capabilities/evaluate/save tools и target-specific validation не входят в текущий generic parser. Normalization, mapping и MP export являются отдельными агентами, а не потерянными этапами parser-агента.

## Исправленные ошибки первоначального Temporal-переноса

- Добавлен native ReAct вместо одноразовой генерации.
- Добавлены живые CLI/worker/tool logs.
- Добавлен ограниченный возврат VerificationReport в конструктор.
- Исправлена передача исходного RAW в конструктор.
- Восстановлены глобальные Grok definitions и описания.
- Добавлены pattern examples и registry conflict checks.
- Восстановлены parser/Grok semantic indexes.
- Исправлено чтение RecordField из SQLite.
- Полная спецификация сохраняется для идентичного reuse.
- Source mismatch исправляется на этапе спецификации, который владеет structure.
- Temporal Web UI включён: из Compose удалён `--headless`.

## Coverage rework после аудита

После обнаружения ложного reuse через широкий BODY дополнительно реализованы:

- ObservedValue с детерминированными offsets вместо LLM offsets;
- stable_identifiers отдельно от динамических идентификаторов;
- materialized record и internal/output capture checks;
- CoverageReport при создании и reuse;
- independent reviewer для создания и reuse;
- repair routing в analysis/specification/construction;
- финальная diff-классификация extend_layer/new_variant;
- parser_evidence ledger для каждого принятого применения;
- общий лимит восьми model invocations;
- capture-safe source field names, запрещающие ложный mismatch вида `source.ip` против `source_ip`;
- `coverage.bind` для semantic aliases и составных значений: модель предлагает CoverageBindingPlan, код проверяет actual record, verification.reuse повторяет bindings, reviewer проверяет их смысл;
- отдельные CandidateEvidence.validation_issues, чтобы parser/schema failure не маскировался binding;
- автоматические тесты в `tests/`, включая Temporal reuse с alias и evidence ledger.

Envelope/payload остаются аналитическими гипотезами и не служат самостоятельным доказательством extend_layer. Diff выполняется по структуре существующего parser.

## Проверки после восстановления

- Native tool call исходного механизма на реальной модели.
- Grok save/get/search/semantic fallback/conflict/idempotency.
- Temporal repair: неверный первый кандидат исправлен на итерации 2.
- Реальный end-to-end `created` с сохранением Grok и тремя embeddings: Grok, Family, parser.
- Temporal UI открыт и проверен в браузере: namespace default, страница workflows.
- Coverage workflow с настоящей LLM: `created`, focused review, Grok registry и parser_evidence.
- `uv run pytest -q`: 345 passed после semantic coverage binding, required-output repair, extraction-quality gate, payload anchor coherence, content-addressed revisions, capture provenance, cross-family checks, JSON, XML, LEEF, CEE, syslog и transforms, включая isolated StageWorkflow, false-reuse/review/evidence, alias/decomposition/required/value mismatch, раннюю specification alignment, inherited bindings в verification.run, opaque/broad/structured negatives, positive/negative anchor probes и constrained `%ASA-4-106100` ↔ `msg_id 106100` alias, verbatim raw capture, canonical revision_id, content dedup, legacy schema, SQLite/Grok races, nested Grok/pipeline spans, Unicode/UTF-8, CEF/CSV/KV escaping, overlap negatives, cross-family prevention, JSON duplicate/malformed/depth/size, single/double escaped JSON→JSON→JSON, XML attributes/entities/CDATA/DTD/malformed/depth, nested XML/JSON, LEEF delimiters, CEE Event/flat/prefix/nested JSON, syslog→JSON→XML / syslog→XML→KV, все 100 совместимых пар Base64/percent, new_family без reusable captures и raw_message canonicalization.
- Evidence ledger остаётся полным для аудита. Для extend_layer baseline ограничен 100 равномерно распределёнными записями из всей истории Family; для new_variant используется только evidence выбранной ревизии. Это предотвращает превышение Temporal payload limit и поддерживает как совместимые расширения, так и специализированные варианты с historical fallback.
- Coverage.bind ограничен двумя highest-score кандидатами; inherited bindings отбрасываются только при точном direct match observed_name/value, а не просто по имени в schema, чтобы сохранить необходимые нормализации. Timeout/attempts передаются в workflow через input args, heartbeat отправляется на каждом model response attempt, HTTP timeout модели подключён из Settings.
- Дополнительное hardening: RAW >1 MiB отклоняется до LLM в workflow и interpretation; cross-family snapshot вычисляется вне write-lock и повторно проверяется только при изменении реестра; percent provenance корректно отображает каждый decoded byte многобайтовых литералов в исходную лексему. Проверено отдельными тестами `test_hardening_edges.py`.
- Качественный контур: Ruff lint/format, `mypy --strict` для `src` и `tests` без `ignore_errors`, `py.typed`, 100% line и 100% branch coverage исходного `src/parser_agent` (3656 statements, 1308 branches). Проверки добавлены в `.github/workflows/test.yml` и задокументированы в README/AGENTS.md/operations.
- Payload anchor coherence проверен через Temporal test server на временной БД: изолированный `verification.run` принимает согласованный anchor, отклоняет parser, остающийся валидным без нужного anchor, и отклоняет dispatch другого события. Пять регрессионных reuse/variant workflow подтверждают, что constrained alias и coverage bindings не блокируются этим gate.
- Первый настоящий LLM-запуск `parser-agent-7e79bf6c-7b89-43c8-aab7-940ded1921d3` на временной БД выявил недостаток construction prompt: parser закреплял `AUTH-42`, но все три dispatch описывали только структуру и получали `payload_anchor_incoherent:AUTH-42`. Workflow завершился terminal StageFailure после трёх repair iterations без сохранения Family/evidence и без зависания. Prompt теперь явно требует дословный stable identifier в dispatch и syntax/equals pin. Повторный `parser-agent-08187cf8-814a-408b-9a4a-6b11b98ee036` создал `auth-42-8970555dcc48` revision 1 с revision_id `55943d914adde534985ad2f2f13dd6f78506d80f1d22e1c08cfbb3d7d8697bfb` за одну construction iteration; verification и independent review приняты. `parser-agent-c24a7cc7-02a4-4b87-af4a-8e0cefcf595a` выполнил reuse на другом IP, evidence выросла 1→2; точный повтор `parser-agent-cfc36240-cd06-44bc-aab4-1a524f804282` снова вернул reused без новой evidence. Во временной SQLite остались одна Family, одна revision/revision_id, две evidence с verification.ok=true и три research results по числу запусков.
- Изолированный `verification.run` `parser-stage-verification-run-bbe739cf-1117-48c0-9110-7662956091a3` без LLM отклонил nested JSON catch-all с `extraction_quality:structured_terminal_value:body` и verification.ok=false.
- Content-addressed revision id: реальная legacy revision вычисляет `2cee4f6be71784b43aee075319ca157b6c165cf05449a69726e8cb11f2e4cbe7`, stored колонка остаётся NULL. На временной БД через Temporal `registry-save-84f80ec5-65d5-4c3d-bea7-177f020523a7` → saved, `registry-save-f4d89581-2ee5-4089-b3d6-761d430ac95c` → unchanged, `acceptance-create-7f2c8890-2398-4e3e-b5f0-23a1ae819e08` записал real-raw-1/real-raw-2. Одна Family row, одинаковый revision_id.
- JSON nested verification `parser-stage-verification-run-344ffcaa-02d8-4bf6-9f02-931cfc5d3072`: three-stage JSON pipeline с двойным escaping вернул ok=true, a=1 и абсолютный span 40..41, который точно указывает на 1 в исходной строке. Это подтверждает композицию escape maps через все parent transforms.
- XML nested verification `parser-stage-verification-run-01300766-5270-452f-a179-2166d1a3c65b`: XML→XML через CDATA вернул ok=true, inner_a_0=1 и span 28..29 с точным значением 1 в исходном CDATA. DTD/entities/malformed/depth также покрыты deterministic tests.
- LEEF→KV verification `parser-stage-verification-run-73b470ff-65c8-4d6a-9ae3-7737f740bef5` и CEE→JSON `parser-stage-verification-run-6a9b5bd8-299b-4075-a258-f9dc0b9da9fa` вернули ok=true, a=1 с абсолютными spans исходной лексемы. LEEF v1/v2, custom/hex delimiters, CEE Event/flat/@cee и duplicate/malformed cases покрыты deterministic tests.
- Трёхслойные syslog pipelines `parser-stage-verification-run-0c61ff0a-60dd-4b52-95e1-66cff8962d3b` (RFC3164→JSON→XML) и `parser-stage-verification-run-1342cc2d-0c21-479b-9f94-8a20dbc3ef42` (RFC5424→XML→KV) вернули ok=true, a=1 с абсолютными spans. Optional app/year/PID, NILVALUE/BOM и SD escapes покрыты deterministic tests.
- Base64→JSON `parser-stage-verification-run-d4490cf8-b3e0-45c6-a1d3-5fbbf615a392` и double percent→percent→KV `parser-stage-verification-run-1f93e1a3-b703-4621-8341-b7d155608a9d` вернули ok=true, a=1 с provenance исходных encoded groups. Все 100 совместимых пар проходят deterministic `span_issues`.
- Полный LLM nested workflow: `parser-agent-f48e5784-eb03-4679-88cd-007a8f1bdf9c` создал Family `a-single-line-syslog-framed-record-an-optional-angle-bracket-pri-7f60b433eff6`, revision 1, revision_id `5c38cf7e897f6b40e3a6c237a6045d7b0a06efbaddd4a91dc153ed5dc0b57677`. `parser-agent-229284db-9901-4f57-a2a7-72600e9f9206` повторно использовал её на `<a>2</a>`: reused, evidence 1→2, verification.ok=true, шесть spans на каждую evidence. Parser — Grok+JSON; XML payload сохраняется как free-text, а не разбирается вложенным XML stage. Старые Families не изменились, cross-family конфликта нет.
- Cross-family negative check через Temporal на временной БД: `registry-save-853745dc-6988-4966-bbad-61e369a4917a` сохранил letters, конфликтный words был отклонён с cross_family_match и без output-файла, непересекающийся `registry-save-d9131db6-7141-4a17-b490-8d4226d4e196` сохранил digits. В БД только две допустимые Families.
- Capture provenance на реальном Temporal/LLM: `parser-agent-75abd7e5-90bb-44fd-8f3c-3dd633864f26` завершился reused с verification.ok=true. Evidence выросла до 3; verification содержит 21 абсолютных CaptureSpan. Для acl_verdict start/end и UTF-8 byte_start/byte_end равны 80/86 и совпадают с фактическим denied в RAW.
- Полный ASA reuse с extraction-quality gate: `parser-agent-2d070ce0-c5aa-41d5-ad2f-ff9e0d34a411` завершился reused после verification.reuse и accepted review. Первый тест выявил ложный broad_capture_without_role на verbatim raw_message; raw/full-raw/internal exclusions исправлены и покрыты отдельным тестом. Повторная запись не создала дубликат evidence: unique evidence осталась 2, revision 1 не менялась.
- Финальная локальная проверка реализации: `uv sync`, compileall для `src tests` и `uv run pytest -q` успешны, 335 passed и 100% line+branch coverage. Реализация опубликована в commit `b9b5966`; GitHub Actions run `46265621139` для этого commit успешно выполнил `uv sync`, compileall и pytest. Заявленные проверки production-ready, включая CI опубликованной реализации, подтверждены. Последующие изменения добавляют Ruff, строгий mypy и обязательное 100% coverage в CI.
- Изолированный первый этап с настоящей LLM: успешный `output/interpretation.json` за 48 секунд, без Grok/registry/web tools.
- Реальный reuse исходной ASA-записи: `parser-agent-b447296c-3872-401b-8c06-8f57545b17a5` прошёл coverage.bind с семью exact aliases, decision=reuse, повторную verification, independent review и acceptance.reuse. Parser/schema failure на несовместимом fixture без binding корректно привёл к unknown.
- Реальная ASA с другими IP/ports: `parser-agent-7bfe2006-8e1c-4b4d-8e4a-e2fd2ee851c4` успешно связал десять aliases и прошёл verification.reuse, но independent review выявил optional/required severity mismatch и сохранённые старые dynamic endpoint values в Family description. После повторного analysis binding не стал обходить required mismatch; итог unknown, новый evidence не добавлен. Это консервативный отказ существующей ревизии, а не доказанный успешный reuse новых endpoint values.
- Reviewer prompt уточнён по фактическому false positive: hypothesis/inferred hex values не являются обязательным observed coverage. Детерминированный runner и раньше требовал только confidence=observed required/optional values.
- Первый полный repair новых IP/ports до numeric/prompt fixes (`parser-agent-b9cb79de-88f3-4f7e-b60e-8c97c2e97e3b`) дошёл до new_variant и двух construction iterations, но завершился terminal model_iteration_limit_exhausted без сохранения. Ложный candidate_selection issue о различии historical baseline и current RAW вызывал лишний analysis/search/binding цикл; reviewer prompt теперь явно запрещает такой отказ. Лимит восьми model invocations не увеличен.
- Phoenix изолированного `coverage.bind`: `parser-stage-coverage-bind-02287ab5-a32f-4c2d-b2f9-7166aee683bd`; activity/agent/LLM/tool spans имеют полные input/output, два LLM spans содержат фактические 9728 и 10898 total tokens. У основного worker PHOENIX_ENABLED был false, поэтому проверка выполнена в отдельной task queue с явным opt-in.
- После решения «парсим, а не нормализуем» numeric consistency gate полностью удалён из кода и prompts. Финальный parsing-only workflow `parser-agent-33da738d-e4dd-4df2-8737-92d81c41ab94` вернул reused на новых IP/ports с исходной revision 1. Evidence вырос с 1 до 2, новая evidence содержит verification.ok=true и шесть bindings. SHA-256 содержимого revision 1 остался `9f49b8f436684a1babd51bfa1c4c08e148f8525983758830e488a3282c574045`; отдельная revision 2 не потребовалась, потому что исходная grammar уже извлекала поля правильно.

## Внешнее ревью: reliability/security hardening

### Исправлено и проверено

- `failure_exception_types=[StageFailure]` на ParserAgentWorkflow: исчерпание repair лимита завершается WorkflowFailureError вместо бесконечного workflow task retry.
- StageFailure на activity преобразуется interceptor в ApplicationError с StageError details; `retryable=false` запрещает Temporal retry.
- Non-retryable test выполняет activity ровно один раз.
- Ambiguous Families возвращают `unknown`, а не poison-record StageFailure.
- Embedding search фильтрует текущую model_name и отклоняет dimension mismatch.
- Grok expansion имеет cap 100000 символов до regex compile; сообщение unknown pattern больше не ссылается на несуществующие built-ins.
- Temporal ports привязаны к 127.0.0.1.
- Web search выключен по умолчанию; snippets помечены untrusted, а промпты запрещают отправлять RAW/observed values.
- Activity logs не печатают exception payload/traceback.
- `httpx2` объявлен прямой зависимостью.
- Добавлен GitHub Actions workflow с compileall/pytest.
- Добавлены тесты на terminal failure, retry mapping, embeddings, expansion, ambiguity и web opt-in.
- Добавлен собственный SearXNG provider: configured endpoint only, optional Bearer auth, untrusted snippets, приоритет над DDGS и отсутствие сети без opt-in. HTTP путь проверен mock-клиентом; реальный SearXNG instance не проверялся.

## ReAct baseline research

- Для неоднозначных несовпадений `decision.run` возвращает внутренний `research`, без static-token и highest-score эвристик. `research.run` возвращает типизированный ResearchProposal с decision/specification/candidate либо unknown. Runner проверяет output contract, baseline в SQLite, соответствие decision/reference и дословную RAW; save tools у модели отсутствуют.
- Temporal end-to-end tests подтверждают создание ревизии через proposal без отдельных specification/construction, повторный research после candidate_selection и unknown как на первом, так и на повторном исследовании. Полный quality gate: 353 passed, 100% line и branch coverage, Ruff и строгий mypy.
- Реальный Cisco corpus запускается итеративно с пустого первоначального Registry: каждый сохранённый parser сначала исполняется на оставшихся строках, в исследование передаётся только первая непокрытая. После трёх начальных Families было покрыто 929/1763; `%ASA-5-106100` создал вторую ревизию существующего семейства и увеличил покрытие до 933.
- Workflow `parser-agent-b8c0a1ec-4839-4273-8c92-480e6bd0b0b4` на ICMP-строке 104 использовал новый research fallback и создал `a-single-line-cisco-asa-syslog-record-for-message-code-106023-a--6bb6a8d768a8@2`. Детерминированный dispatch следующих строк подтвердил 973/1763: новая ревизия добавила 40 ICMP-записей. Это доказывает работоспособность ReAct fallback на реальных Temporal, SQLite и LLM, но не завершение всего corpus.
- Строка 201 с `Deny protocol 47` не завершена успешно. Диагностический `parser-agent-ccaa98f5-d110-4261-afb7-6016e7965c76` создал `@3`, но последующий dispatch выявил два дефекта регрессии: baseline содержал evidence только предыдущей ревизии, а старый parser исполнялся на всей истории вместо нового candidate. Регрессивная `@3` удалена только из временной БД после резервного копирования. Исправлено по типу решения: для extend_layer baseline объединяет всю историю Family (до 100 samples), и candidate исполняется на всех historical observations; для new_variant прежний parser проверяется только на evidence выбранной ревизии, а специализированный candidate — на новых observations. Temporal tests и полный gate подтверждают оба режима.
- Ранние protocol-47 workflows `parser-agent-19e7837e-cb81-46e9-ae10-58fce6509b2c` и `parser-agent-0efde648-f29b-42b3-bb67-c981841f209f` отклонили несовместимые candidates через baseline_regression_failed; `parser-agent-07cf98e9-0ae6-45da-a581-ac0d5facbe14` не вернул валидный ResearchProposal. После kind-dependent regression protocol 47 успешно создан как `a-single-line-cisco-asa-syslog-record-for-message-code-106023-a--6bb6a8d768a8@3` и покрыл две соответствующие записи; покрытие стало 975/1763.
- Token/context optimization: research получает только компактные CandidateEvidence без trace/spans/messages и 15 focused tools, specification/construction лишены registry-wide Family tools, `get_parser_baseline` исключает прежние verification/strategy/format_features/pitfalls, Family search возвращает только latest revisions с точечным доступом к истории через available_revisions. Один успешный research использовал 234007 total tokens вместо 972139 до оптимизации: сокращение примерно 76%.
- PIX-строка 853 создала `asa-4-106023-1fe9a146d039@2` и добавила 750 покрытых записей, строка 867 — ревизию @3. `%ASA-6-106100` создал третью ревизию своего семейства. Дополнительная ASA-вариация создана как `cisco-asa-security-appliance-syslog-event-for-access-list-messag-2f3ea4e8c965@4`. На момент фиксации подтверждено 1747/1763; обработка оставшихся 16 записей ещё не завершена. Runner использует latest-first с historical fallback, поэтому специализированные ревизии совместно покрывают corpus.

### Сознательно оставлено следующей работой

- Byte budget для RAW реализован в исполнителях; отдельный diagnostic preview специальных/Unicode/control символов и политика нечитаемых входных байтов остаются следующей работой.
- Гонка номера revision при параллельных workflow.
- Cost pricing и реальный LLM-call budget вместо одних только model activity invocations; фактические token counts уже передаются в Phoenix, когда provider их возвращает.
- Полная миграция старых данных и feedback lifecycle.
- Encryption codec для RAW в Temporal history.
- Production authorization/policy для debug StageWorkflow.
- Обобщение model adapter за пределами ChatDeepSeek и удаление старых provider-specific defaults.
- Anchor coherence требует дословного stable identifier в исходном RAW; скрытые до decoding идентификаторы пока приводят к консервативному отказу и требуют отдельного provenance-aware доказательства.
