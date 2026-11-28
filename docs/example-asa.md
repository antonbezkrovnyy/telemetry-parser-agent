# Реальный пример: Cisco ASA по одному этапу за раз

Это разбор фактически выполненной цепочки на настоящей LLM и Docker Temporal. Все перечисленные JSON-файлы существуют в `output/`. Это не scripted model и не предполагаемый пример.

Пример является историческим снимком реального **создания** первой ревизии. Последующие security/reliability fixes меняют сетевые defaults и failure handling. Semantic coverage binding добавил `CandidateEvidence.validation_issues` и `CoverageReport.bindings`; этих полей нет в старых JSON-файлах создания с пустым CandidateSet. Актуальный контракт и реальный reuse путь описаны в [coverage.bind](stages/03a-coverage.md) и [аудите](migration-audit.md).

## Исходная запись

```text
<132>Feb 12 2023 13:00:30 10.11.200.67 : %ASA-4-106100: access-list CSM_FW_ACL_ denied tcp Outside/131.9.85.43(14015) -> PUB_DMZ/191.189.210.52(22) hit-cnt 1 first hit [0x6921d058, 0x00000000]
```

Исходный input: [examples/stages/interpretation.json](../examples/stages/interpretation.json).

## Карта файлов

| Этап | Input | Output | Фактический результат |
|---|---|---|---|
| 1. interpretation | `interpretation.json` из examples | [output/interpretation.json](../output/interpretation.json) | 19 observed values; успех за 48 с |
| 2. search | [search-input.json](../output/search-input.json) | [candidates.json](../output/candidates.json) | Пустой candidates: реестр Families был пуст |
| 3. execution | [execution-input.json](../output/execution-input.json) | [execution.json](../output/execution.json) | Пустой evidence array |
| 4. decision | [decision-input.json](../output/decision-input.json) | [decision.json](../output/decision.json) | `new_family` |
| 5. specification | [specification-input.json](../output/specification-input.json) | [specification.json](../output/specification.json) | 20 output fields; 146 с |
| 6. construction | [construction-input.json](../output/construction-input.json) | [construction.json](../output/construction.json) | Grok, 12 patterns, 2 layers; 71 с |
| 7. verification | [verification-input.json](../output/verification-input.json) | [verification.json](../output/verification.json) | ok=true, issues=[] |
| 8. review | [review-input.json](../output/review-input.json) | [review.json](../output/review.json) | accepted=true, issues=[] |
| 9. classify | [classify-input.json](../output/classify-input.json) | [classified-decision.json](../output/classified-decision.json) | Окончательный `new_family` |
| 10. revision | [revision-input.json](../output/revision-input.json) | [revision.json](../output/revision.json) | Revision 1 и исходная evidence |
| 11. save | [registry-save-input.json](../output/registry-save-input.json) | [registry-save.json](../output/registry-save.json) | saved, indexed=true |
| 12. acceptance | [acceptance-create-input.json](../output/acceptance-create-input.json) | [outcome.json](../output/outcome.json) | created, research_id=1 |

Каждый output — чистый JSON результата activity. Input-файлы формируются для ручного запуска и могут содержать pretty JSON, поэтому их размер не равен размеру compact prompt модели.

# 1. `interpretation.json`

Тип: `InitialInterpretation`.

| Поле | Фактическое значение/смысл |
|---|---|
| `summary` | Описание Cisco ASA ACL denial с PRI, timestamp, endpoints, hit count и hash pair. |
| `envelope` | `<132>Feb 12 2023 13:00:30 10.11.200.67`. |
| `payload` | Строка начиная с `%ASA-4-106100:` и заканчивая hash pair. |
| `identifiers` | `106100`, `131.9.85.43:14015`, `191.189.210.52:22`, `CSM_FW_ACL_`. |
| `stable_identifiers` | `[]`: модель не выбрала стабильный ключ. Revision поэтому использует essence + hash. |
| `observed_values` | 19 значений: PRI, timestamp, host, ASA header/id/severity, ACL, action, protocol, interfaces, IP, ports, hit count/marker и два hash. |
| `participants` | `131.9.85.43:14015`, `191.189.210.52:22`. |
| `action` | `denied`. |
| `result` | `denied`. |
| `uncertainties` | Повторные цифры, embedded severity, разделитель, trailing underscore, hash semantics, timezone и локальные interface aliases. |
| `search_query` | Смысловой запрос Cisco ASA 106100 ACL flow logging для следующего этапа. |

Каждый элемент `observed_values`:

| Поле | Объяснение |
|---|---|
| `value` | Точная подстрока исходного RAW. |
| `proposed_name` | Capture-safe имя будущего поля, например `source_ip`. |
| `meaning` | Смысл по мнению модели. |
| `confidence` | `observed`, `inferred` или `hypothesis`. Например, назначение второго zero hash — hypothesis. |
| `parser_requirement` | `required_output` или `optional_output` в этом примере. |
| `occurrences` | Все `[start:end]` точных вхождений, вычисленные runner. |
| `ambiguous_location` | True для повторяющихся значений, например `1` и `4`; это не ошибка само по себе. |

Подробное объяснение: [страница первого этапа](stages/01-interpretation.md).

# 2. `candidates.json`

Тип: `CandidateSet`.

```json
{
  "query": "Cisco ASA syslog message 106100 access-list flow logging denied first hit interval hit count bracketed hash value format",
  "candidates": []
}
```

| Поле | Объяснение |
|---|---|
| `query` | Фактический запрос к SemanticIndex. |
| `candidates` | Массив CandidateReference. Пуст, поскольку в parser_families ещё нет ревизий. |

При наличии кандидатов каждый содержит `family_id`, `revision`, `score`. Score только ранжирует и не доказывает совпадение.

# 3. `execution.json`

Фактический результат:

```json
[]
```

Это array `CandidateEvidence`. Поскольку candidates пуст, исполнений не было. При непустом результате каждый элемент содержит:

| Поле | Объяснение |
|---|---|
| `candidate` | CandidateReference исполненной ревизии. |
| `matched` | True только при parser/schema/coverage success. |
| `parser_result` | Captures, residual, error, trace, failed_layer. |
| `coverage` | CoverageReport для observed values. |
| `record` | Materialized captures + raw + static equals. |
| `issues` | Ошибки исполнения, схемы и покрытия. |

# 4. `decision.json`

Тип: `ResearchDecision`.

| Поле | Фактическое значение | Объяснение |
|---|---|---|
| `kind` | `new_family` | Нет кандидатов, требуется новая Family. |
| `family_id` | null | Существующая Family не выбрана. |
| `revision` | null | Baseline revision отсутствует. |
| `baseline` | null | Registry baseline не загружается. |
| `reason` | `No existing candidate is available` | Машинная причина решения. |

# 5. `specification.json`

Тип: `SemanticSpecification`.

| Поле | Фактическое содержимое |
|---|---|
| `essence` | Cisco ASA 106100 ACL flow event с envelope/payload, endpoint и hit metadata. |
| `structure` | 21 слой/путь от `$` до значений payload. |
| `strategy` | 8 проектных решений разбора. |
| `record_schema` | 20 выходных полей. |
| `format_features` | 9 свойств формата и их следствий. |
| `pitfalls` | 9 неоднозначностей с механизмом и разрешением. |

## `StructureLayer`

| Поле | Объяснение | Пример |
|---|---|---|
| `path` | Логический путь | `$.payload.source_ip` |
| `format` | Наблюдаемый формат | `IPv4 address ...` |
| `role` | `envelope`, `payload` или `value` | `value` |
| `transform` | Преобразование или null | Strip `<...>` у PRI |
| `confidence` | observed/inferred/hypothesis | `observed` |

## Фактическая `record_schema`

| name | category | type | required | source |
|---|---|---|---|---|
| raw_message | dynamic | string | true | `$` |
| syslog_priority | dynamic | integer | true | `$.syslog_priority` |
| event_timestamp | dynamic | timestamp | true | `$.event_timestamp` |
| syslog_host | dynamic | ipv4 | true | `$.syslog_host` |
| asa_message_header | dynamic | string | true | `$.payload.asa_message_header` |
| asa_severity | dynamic | integer | false | `$.payload.asa_severity` |
| asa_message_id | static | string | true | `literal 106100` |
| access_list_name | dynamic | string | true | `$.payload.access_list_name` |
| acl_verdict | dynamic | string | true | `$.payload.acl_verdict` |
| transport_protocol | dynamic | string | true | `$.payload.transport_protocol` |
| source_interface | dynamic | string | true | `$.payload.source_interface` |
| source_ip | dynamic | ipv4 | true | `$.payload.source_ip` |
| source_port | dynamic | integer | true | `$.payload.source_port` |
| destination_interface | dynamic | string | true | `$.payload.destination_interface` |
| destination_ip | dynamic | ipv4 | true | `$.payload.destination_ip` |
| destination_port | dynamic | integer | true | `$.payload.destination_port` |
| hit_count | dynamic | integer | true | `$.payload.hit_count` |
| hit_count_marker | dynamic | string | false | `$.payload.hit_count_marker` |
| flow_hash_id | dynamic | hex32 | false | `$.payload.flow_hash_id` |
| flow_hash_id_secondary | dynamic | hex32 | false | `$.payload.flow_hash_id_secondary` |

`source=literal 106100` является текстовым обозначением static key; dynamic sources проверяются против structure paths.

## `FormatFeature`

- `property` — свойство формата;
- `implication` — обязательное следствие для разбора.

## `Pitfall`

- `name` — название проблемы;
- `mechanism` — как она приводит к ошибке;
- `remediation` — способ устранения.

# 6. `construction.json`

Тип: `ParserCandidate`.

| Поле | Фактическое содержимое |
|---|---|
| `parser` | Полный ParserDefinition kind=grok. |
| `observations` | Одна Observation с неизменным RAW и expected values. |
| `family_description` | Семантика и границы стабильной Family. |
| `parser_description` | Вход, слои, output, причина и ограничения конкретной ревизии. |

## `ParserDefinition`

| Поле | Значение/смысл |
|---|---|
| `kind` | `grok`; pipeline stages не используются. |
| `patterns` | 12 полных GrokPattern. |
| `layers` | `syslog_envelope(source=raw)` и `asa_106100_payload(source=payload)`. |
| `stages` | `[]`, потому что kind не pipeline. |
| `constraints` | `asa_message_id=106100`, `asa_severity=4`. |

Фактические pattern names:

```text
SYSLOG_PRI
ASA_TIMESTAMP
IPV4
ASA_ACL_NAME
ASA_VERDICT
ASA_TRANSPORT
ASA_IFACE
L4_PORT
POSINT
HEX32
ASA_SEV_106100
ASA_MSG_106100
```

## `GrokPattern`

- `name` — имя для `%{NAME}` или `%{NAME:capture}`;
- `definition` — regex тело;
- `description` — назначение и границы;
- `positive_examples` — полные входы, которые обязаны совпасть;
- `negative_examples` — полные входы, которые обязаны быть отклонены.

## `GrokLayer`

- `name` — диагностическое имя;
- `source` — raw или capture предыдущего слоя;
- `pattern` — полное Grok-выражение слоя.

## `Observation`

- `raw` — исходная строка без изменений;
- `expected` — ожидание `field → value`; integer values сравниваются через строковое представление фактического capture.

## `FamilyDescription`

Поля: `summary`, `event_semantics`, `envelope_and_payload`, `dispatch`, `applicability`, `exclusions`.

## `ParserDescription`

Поля: `summary`, `input_contract`, `layering`, `output_contract`, `revision_reason`, `regression_and_limitations`.

# 7. `verification.json`

Тип: `VerificationReport`.

```json
{
  "ok": true,
  "baseline": [],
  "issues": []
}
```

| Поле | Объяснение |
|---|---|
| `ok` | Все observations, coverage и contract checks успешны. |
| `candidate` | Результат по каждому observation; здесь один. |
| `baseline` | Пусто: прежней ревизии нет. |
| `issues` | Верхнеуровневые проблемы; пусто. |

Каждый элемент `candidate` содержит:

| Поле | Объяснение |
|---|---|
| `observation` | Порядковый номер observation, начиная с 1. |
| `ok` | Успех конкретного observation. |
| `captures` | Фактические строковые captures, включая internal `payload`. |
| `residual` | Пустая строка: весь RAW совпал. |
| `failed_layer` | Null: ошибки слоя нет. |
| `issues` | Ошибки конкретного observation; пусто. |
| `record` | Materialized output без internal `payload`; содержит RAW и static values. |
| `coverage` | CoverageReport для observed values. |

`coverage` содержит:

- `ok=true`;
- `covered_fields` — список покрытых output fields;
- `issues=[]`.

# 8. `review.json`

Тип: `ReviewReport`.

| Поле | Фактическое значение |
|---|---|
| `accepted` | true |
| `summary` | Детальное обоснование независимого повторного исполнения и покрытия всех 19 observed values. |
| `issues` | `[]`: нет блокирующих проблем. |

Reviewer отдельно отметил non-blocking особенности, например internal payload, optional severity и ограничения языка constraints. Они остались в summary, а не в issues.

# 9. `classified-decision.json`

Тип: ResearchDecision, те же поля, что decision.json.

| Поле | Значение |
|---|---|
| `kind` | `new_family` |
| `family_id` | null |
| `revision` | null |
| `baseline` | null |
| `reason` | `Change classified from the verified baseline diff: new_family` |

Baseline отсутствует, поэтому diff-классификатор не может выбрать extend/new_variant.

# 10. `revision.json`

Тип: `RevisionPlan`.

| Поле | Фактическое значение/смысл |
|---|---|
| `family_id` | `a-single-line-cisco-asa-rfc3164-style-syslog-record-whose-header-9ece4e3bcc05` |
| `revision` | 1 |
| `parser` | Проверенный ParserCandidate.parser. |
| `specification` | Полная SemanticSpecification. |
| `record_schema` | Схема из specification, продублированная для прямого доступа реестра. |
| `evidence` | Массив с одной исходной RAW. |
| `family_description` | Описание Family из кандидата. |
| `parser_description` | Описание ревизии из кандидата. |
| `verification` | Полный успешный VerificationReport. |

Family id получен из essence, потому что stable_identifiers пуст. Суффикс `9ece4e3bcc05` — первые 12 hex SHA-256 identity.

# 11. `registry-save.json`

Тип: `StoredRevision`.

| Поле | Значение/смысл |
|---|---|
| `family_id` | Тот же Family id из RevisionPlan. |
| `revision` | 1 |
| `status` | `saved`: выполнен новый INSERT, а не unchanged. |
| `content` | Полное сериализованное содержимое ревизии. |
| `indexed` | true: Family и parser embeddings созданы. |

`content` содержит ключи:

- `parser`;
- `specification`;
- `record_schema`;
- `evidence`;
- `family_description`;
- `parser_description`;
- `verification`.

Фактически после этапа была одна Family, 13 глобальных Grok patterns и 15 embeddings, включая записи от прежних исследований в той же БД.

# 12. `outcome.json`

Тип: `ResearchOutcome`.

```json
{
  "status": "created",
  "family_id": "a-single-line-cisco-asa-rfc3164-style-syslog-record-whose-header-9ece4e3bcc05",
  "revision": 1,
  "research_id": 1,
  "reason": null,
  "error": null
}
```

Дополнительно присутствует `response`.

| Поле | Объяснение |
|---|---|
| `status` | `created`: исследование создало и приняло ревизию. |
| `response` | Полный Response: SemanticSpecification + ParserDefinition. |
| `family_id` | Созданная/выбранная Family. |
| `revision` | Номер ревизии. |
| `research_id` | ID записи в research_results; здесь 1. |
| `reason` | Null: это не unknown. |
| `error` | Null: успешный ответ не содержит ошибки. |

`Response` повторяет поля `essence`, `structure`, `strategy`, `record_schema`, `format_features`, `pitfalls` и добавляет `parser`.

## Итоговая БД

После acceptance.create:

```text
parser_families     = 1
grok_patterns       = 13
semantic_embeddings = 15
parser_evidence     = 1
research_results    = 1
```

Evidence и research result появляются только на acceptance.create, а не на registry.save.

## Сеть и побочные эффекты по этапам

| Этап | Внешние вызовы | Запись/изменение данных |
|---|---|---|
| interpretation | Настоящий LLM API; web/search отсутствуют | Output JSON; feedback только при явном report_feedback. Сам analysis в прикладную БД не сохраняется |
| search | Embedding API при настроенном провайдере | Чтение registry; candidates JSON |
| execution | Нет | Чтение точных ревизий; execution JSON |
| decision | Нет | Только decision JSON |
| specification | LLM API; доступны read/Grok/web tools, но web в этой цепочке не использовался | specification JSON; возможен feedback |
| construction | LLM API; доступны execution/registry/web tools, web не использовался | candidate JSON; save_grok_pattern может сохранять глобальные атомы уже на этом этапе |
| verification | Нет LLM | Локальное исполнение, чтение Grok registry; verification JSON |
| review | Отдельный LLM API; focused read/execute tools | review JSON; reviewer не имеет save tools |
| classify | Нет | Только окончательное решение |
| revision | Нет | Только RevisionPlan JSON |
| registry.save | Embeddings API | parser_families, grok_patterns, semantic_embeddings |
| acceptance.create | Нет | outcome JSON, research_results, parser_evidence |

Таким образом отсутствие web-поиска в этой цепочке не означает отсутствие сети вообще: модельные этапы вызывают LLM API, search/save используют embedding API. Первый этап embeddings не вызывает.

## Граница примера

Этот запуск доказывает успешную обработку одной конкретной записи и её сохранение. Он не доказывает корректность parser на всех других ASA 106100 вариантах. Для других записей нужны дополнительные observations, coverage и baseline regression.
