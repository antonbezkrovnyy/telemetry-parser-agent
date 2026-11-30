# Контракты данных

Все модели находятся в `src/parser_agent/contracts.py` и наследуют `ContractModel` с `extra="forbid"`. Любое неизвестное поле в ответе модели или входе вызывает `ValidationError`. Это относится и к финальному JSON ReAct-агента.

## Вход

### `SourceConfig`

| Поле | Тип/умолчание | Смысл |
|---|---|---|
| `default_year` | `int | None`, 1..9999 | Внешний год для источника без года. Передаётся модели в JSON; детерминированный parsing его не применяет. |
| `timezone` | `str | None` | Внешняя timezone источника. Передаётся модели; автоматического преобразования времени нет. |

### `RawObservation`

| Поле | Тип/умолчание | Смысл |
|---|---|---|
| `raw` | непустая строка | Полная исходная запись без изменений. |
| `source` | `SourceConfig()` | Внешние сведения об источнике. |
| `target` | `"research"` | Целевой режим. В текущем workflow не используется для выбора другого исполнителя. |

Создаётся CLI и является единственным аргументом workflow.

## Предварительная интерпретация

### `InitialInterpretation`

| Поле | Тип | Назначение/потребитель |
|---|---|---|
| `summary` | непустая строка | Краткое описание события. |
| `envelope` | `str | None` | Наблюдаемый конверт. |
| `payload` | `str | None` | Наблюдаемое тело. |
| `identifiers` | `list[str]` | Наблюдаемые идентификаторы для предварительного решения и fallback при выборе baseline по static identifier. |
| `stable_identifiers` | `list[str]` | Только стабильные ключи события; используются для нового family id, выбора единственного baseline по static identifier и positive/negative anchor coherence в verification. |
| `observed_values` | `list[ObservedValue]` | Независимо наблюдаемые значения для coverage. |
| `participants` | `list[str]` | Участники события. |
| `action` | `str | None` | Действие. |
| `result` | `str | None` | Результат действия. |
| `uncertainties` | `list[str]` | При непустом списке и неуспешных кандидатах обычно направляет ветку в ReAct research; доказанный required-contract variant обрабатывается детерминированно. |
| `search_query` | непустая строка | Запрос в `search.run`. |

### `ObservedValue` и `ValueOccurrence`

ObservedValue содержит exact `value`, capture-safe `proposed_name` по `[A-Za-z_][A-Za-z0-9_]*`, `meaning`, `confidence`, `parser_requirement`, вычисленные runner `occurrences` и `ambiguous_location`. LLM не вычисляет offsets. `required_output` и `optional_output` обязаны быть materialized; `free_text`/`unknown` не скрывают известную семантику.

ValueOccurrence содержит неотрицательные `start/end`, полученные детерминированным поиском. Повторность отмечается на уровне значения и не блокирует однозначно проверенный capture.

## Поиск и исполнение существующих кандидатов

### `CandidateReference`

- `family_id: str` — непустой идентификатор;
- `revision: int >= 1` — точная ревизия;
- `revision_id: str | None` — 64 lowercase hex content hash, обогащается при чтении исполненной ревизии;
- `score: float | None` — поисковый score, не доказательство совпадения.

### `CandidateSet`

- `query: str` — фактический запрос;
- `candidates: list[CandidateReference]` — кандидаты для исполнения.

### `CaptureSpan`

| Поле | Тип | Смысл |
|---|---|---|
| `field` | capture-safe имя | Capture, которому принадлежит provenance. |
| `layer` | непустая строка | Grok layer/pipeline stage исполнения. |
| `start`, `end` | int >=0 | Абсолютные character offsets в исходном RAW; end исключён. |
| `byte_start`, `byte_end` | int >=0 | Абсолютные UTF-8 byte offsets для zero-copy/compiled consumers. |
| `verbatim` | bool, default true | Capture value равно RAW lexeme; false при unescape/quote transforms. |
| `segments` | `list[ProvenanceSegment]` | Mapping decoded offsets в исходную лексему с учётом всех parent transforms. |

`ProvenanceSegment` содержит `input_start/input_end` в decoded stage input и `output_start/output_end` в исходной лексеме. Pipeline компонует такие сегменты по цепочке вложенности вместо простого прибавления parent offset.

End/byte_end не могут предшествовать start/byte_start. Provenance указывает на исходную лексему, поэтому decoded capture может отличаться от raw substring.

### `ParserResult`

| Поле | Тип | Смысл |
|---|---|---|
| `ok` | bool | Полный успех исполнения. |
| `captures` | `dict[str,str]` | Извлечённые строковые значения. |
| `spans` | `list[CaptureSpan]` | Provenance каждого capture в исходном RAW. |
| `residual` | строка, по умолчанию пустая | Неразобранный остаток. |
| `error` | `str | None` | Ошибка исполнения. |
| `trace` | `list[dict]` | Детали слоёв/стадий. |
| `failed_layer` | `str | None` | Имя неуспешного слоя или стадии. |

### `CandidateEvidence`

- `candidate: CandidateReference` — исполненная ревизия;
- `matched: bool` — `result.ok && validation.ok && coverage.ok`;
- `parser_result: ParserResult` — фактический результат;
- `coverage: CoverageReport` — покрытые поля и CoverageIssue;
- `record: dict[str,str]` — materialized captures, raw и static equals;
- `validation_issues: list[str]` — только ошибки parser execution, схемы, ограничений и residual;
- `issues: list[str]` — validation_issues плюс сообщения CoverageIssue.

### `CoverageBinding` и `CoverageBindingPlan`

`CoverageBinding` связывает `observed_name` с непустым `record_fields`, явным `relation=exact|contains|decomposes` и текстовым `reason`. Exact/contains требуют одно поле, decomposes — минимум два. Plan содержит только список `bindings` и является ответом модели `coverage.bind`, а не доказательством сам по себе.

### `CoverageReport` и `CoverageIssue`

CoverageReport содержит `ok`, фактические materialized `covered_fields`, `issues` и предложенные `bindings`. CoverageIssue содержит стабильный `code`, `message`, optional `field` и `evidence_value`. Прямые коды: `observed_field_not_declared`, `required_output_contract_mismatch`, `uncovered_observed_field`. Binding-коды: `binding_unknown_observed_value`, `binding_not_applicable`, `binding_arity_mismatch`, `binding_field_not_declared`, `binding_field_reused`, `binding_redundant_exact_match`, `binding_ambiguous_values`, `binding_value_mismatch`, `duplicate_coverage_binding`.

Runner требует exact equality, наличие компонента для contains и всех различных непустых компонентов для decomposes. Required observed value нельзя связать с optional record field; одно record field не может доказывать несколько observed values. Bindings повторно применяются в verification.reuse и сохраняются внутри VerificationReport в evidence ledger.

Дополнительные extraction-quality коды: `opaque_analysis` (нет observed trust anchors), `broad_capture_without_role` (широкий capture без observed semantic role), `structured_terminal_value` (вложенные JSON/CEF/CSV/KV/IP:port в терминальном значении >25% RAW). Они записываются в CoverageReport и в VerificationReport.issues с префиксом `extraction_quality:`.

## Решение

`DecisionKind = reuse | extend_layer | new_variant | new_family | research | unknown`. `research` — внутренняя ветка ReAct baseline research, а не терминальный результат.

### `ResearchDecision`

| Поле | Обязательность | Использование |
|---|---|---|
| `kind` | всегда | Ветвление workflow. |
| `family_id` | опционально | Существующая Family для reuse/расширения. |
| `revision` | `int >= 1` или null | Выбранная ревизия; для новой ревизии планировщик прибавляет 1. |
| `baseline` | `CandidateReference | None` | Признак загрузки baseline. |
| `reason` | непустая строка | Причина решения; попадает в feedback при unknown. |

Pydantic не требует family_id/revision для конкретного kind; согласованность предварительного решения обеспечивает `DecisionActivity`, а выбранного ReAct baseline — `ResearchActivity`.

### `ResearchProposal`

| Поле | Тип | Назначение |
|---|---|---|
| `decision` | `ResearchDecision` | `extend_layer`, `new_variant`, `new_family` или `unknown`. |
| `specification` | `SemanticSpecification | None` | Обязательна для actionable proposal, запрещена при unknown. |
| `candidate` | `ParserCandidate | None` | Обязателен для actionable proposal, запрещён при unknown. |

`reuse` и повторный `research` внутри proposal запрещены Pydantic validator. `ResearchActivity` дополнительно проверяет observed output contract, существование baseline в SQLite, совпадение family/revision с reference, отсутствие baseline у new_family и дословное совпадение первой candidate observation с исходной RAW.

## Семантическая спецификация

### `StructureLayer`

- `path: str` — уникальный логический путь;
- `format: str` — формат содержимого;
- `role: envelope | payload | value`;
- `transform: str | None` — преобразование к содержимому;
- `confidence: observed | inferred | hypothesis`.

### `RecordField`

- `name: str` — capture-safe имя `[A-Za-z_][A-Za-z0-9_]*`; точки, `@` и taxonomy-имена запрещены;
- `category: static | dynamic`;
- `type: str` — логический тип;
- `required: bool`;
- `source: str` — путь или источник значения; специальное `raw` использует `$`. Одиночное `raw_message` канонизируется в `raw` после specification.

Типизированной проверки «source обязан существовать в structure» в Pydantic нет: это требование промпта спецификации.

### `FormatFeature`

- `property: str` — свойство формата;
- `implication: str` — следствие для разбора.

### `Pitfall`

- `name: str`;
- `mechanism: str` — механизм ошибки;
- `remediation: str` — способ разрешения.

### `SemanticSpecification`

| Поле | Тип |
|---|---|
| `essence` | непустая строка |
| `structure` | `list[StructureLayer]` |
| `strategy` | `list[str]` |
| `record_schema` | `list[RecordField]` |
| `format_features` | `list[FormatFeature]` |
| `pitfalls` | `list[Pitfall]` |

Спецификация сохраняется целиком в ревизии и используется для идентичного ответа при `reuse`.

## Парсер

### `GrokPattern`

- `name`, `definition`, `description` — непустые строки;
- `positive_examples`, `negative_examples` — списки строк, по умолчанию пустые.

Требование хотя бы одного положительного/отрицательного примера задаётся также `save_grok_pattern`; сам контракт допускает пустые списки. Независимый `verification.run` вызывает `grok.validate_patterns` для всех Grok-конструкций кандидата и проверяет определения на конфликт с глобальным реестром.

### `GrokLayer`

- `name: str`;
- `source: str`;
- `pattern: str`.

### `PipelineStage`

- `name: str`;
- `codec: grok | cef | csv | kv | json | xml | leef | cee | syslog | base64 | percent`;
- `source: str`;
- `params: dict[str,Any]`.

### `FieldConstraint`

| Поле | Семантика |
|---|---|
| `field` | Capture/поле, к которому относится правило. |
| `equals` | Ожидаемое стабильное значение; `None` означает отсутствие проверки равенства. |
| `allowed_when` | Если поле присутствует, другие captures должны иметь одно из перечисленных значений. |
| `required_when` | Если все условия совпали, поле обязано быть непустым. |
| `description` | Смысловое обоснование. |

### `ParserDefinition`

| Поле | Grok | Pipeline |
|---|---|---|
| `kind` | `grok` | `pipeline` |
| `patterns` | Полный набор определений | Обязан быть пустым |
| `layers` | Непустой список | Обязан быть пустым |
| `stages` | Обязан быть пустым | Непустой список |
| `constraints` | Допустимы | Допустимы |

`model_validator` отклоняет смешение режимов. Для Grok patterns могут быть пустыми только если layers не ссылаются на именованные паттерны.

## Наблюдения и baseline

### `Observation`

- `raw: str` — непустая исходная строка;
- `expected: dict[str,str|int|float|bool]` — ожидаемые captures; фактическое строковое значение сравнивается с `str(expected)`.

### `ParserBaseline`

Содержит optional `revision_id`, `kind`, `require_backward_compatibility`, Grok `layers`, `patterns` в форме имя→definition, pipeline `stages`, прежние `record_schema`, `observations` и `constraints`. Флаг true задаётся только для extend_layer и выбирает объединённую историю evidence с исполнением нового candidate; false оставляет evidence выбранной ревизии для проверки прежнего parser при new_variant. Если прежняя схема пуста, проверка использует схему кандидата.

## Кандидат и проверка

### `FamilyDescription`

Шесть обязательных непустых строк: `summary`, `event_semantics`, `envelope_and_payload`, `dispatch`, `applicability`, `exclusions`. Описывает стабильное семейство, а не одну ревизию.

### `ParserDescription`

Шесть обязательных непустых строк: `summary`, `input_contract`, `layering`, `output_contract`, `revision_reason`, `regression_and_limitations`.

### `ParserCandidate`

- `parser: ParserDefinition`;
- `observations: list[Observation]` — минимум одно;
- `family_description: FamilyDescription`;
- `parser_description: ParserDescription`.

### `VerificationReport`

- `ok: bool` — кандидат и baseline успешны;
- `candidate: list[dict]` — результат по каждому observation;
- `baseline: list[dict]` — для extend_layer результаты нового candidate на истории, для new_variant результаты прежнего parser на evidence выбранной ревизии;
- `issues: list[str]` — общие причины вроде `candidate_validation_failed`, включая `payload_anchor_missing` и `payload_anchor_incoherent`.

Детальные ошибки captures находятся внутри элементов `candidate`/`baseline`, а не только в верхнеуровневом `issues`. Anchor issues находятся на верхнем уровне: negative probe является отдельной проверкой согласованности, а не observation пользователя.

## Независимый review

### `ReviewIssue`

`area=analysis|specification|parser|candidate_selection`, стабильный `code`, `message` и `evidence`. Area определяет владельца следующего исправления.

### `ReviewReport`

`accepted`, непустой `summary`, `issues`. Accepted с issues, rejected без issues и accepted при verification.ok=false отклоняются runner.

### `ReviewRequest`

Объединяет RawObservation, InitialInterpretation, ResearchDecision, SemanticSpecification, ParserCandidate, VerificationReport и признак `reuse`. Используется одним независимым reviewer invocation.

## Сохранение

### `RevisionPlan`

- `family_id: str`, `revision: int >= 1`;
- `revision_id: str | None` — вычисляется validator как SHA-256 canonical parser/specification/schema/descriptions; supplied mismatch отклоняется;
- `parser: ParserDefinition`;
- `specification: SemanticSpecification`;
- `record_schema: list[RecordField]`;
- `evidence: list[str]`, минимум одна строка;
- `family_description`, `parser_description`;
- `verification: VerificationReport`.

### `StoredRevision`

- `family_id`, `revision`;
- `revision_id` — обязательные 64 lowercase hex;
- `status: saved | unchanged`;
- `content: dict` — сериализованное содержимое ревизии;
- `indexed: bool` — результат `family_indexed and parser_indexed`; для unchanged ревизии ensure повторяется, поэтому значение отражает фактическое состояние индексации.

## Ответ

### `Response`

Состоит из всех полей `SemanticSpecification` плюс `parser: ParserDefinition`. Не содержит family/revision: они находятся в `ResearchOutcome`.

### `ResearchOutcome`

| Поле | Смысл |
|---|---|
| `status` | `reused`, `created`, `unknown`, `failed`; последний текущий workflow не возвращает. |
| `response` | Полный Response для created/reused, иначе null. |
| `family_id`, `revision` | Выбранная ревизия для created/reused. |
| `revision_id` | Content hash выбранной ревизии для created/reused, иначе null. |
| `research_id` | ID строки `research_results` для created/reused. |
| `reason` | Причина unknown. |
| `error` | Зарезервировано; текущий workflow передаёт ошибки через исключения. |

## Наблюдение и ошибки

### `WorkflowProgress`

- `current_stage="queued"`;
- `completed_stages: list[str]`;
- `decision: DecisionKind | None`;
- `repair_iteration: int >= 0`.

Список может содержать повторные `construction.run`/`verification.run`, потому что отражает каждый успешный вызов.

### `StageRequest`

Используется изолированным `StageWorkflow`:

- `stage: str` — точное имя activity из whitelist;
- `arguments: dict[str,Any]` — именованные аргументы. Неизвестные/отсутствующие обязательные имена отклоняются до вызова activity; TypeAdapter восстанавливает вложенные контракты;
- `activity_timeout_seconds: float = 180`, >0 — start_to_close timeout activity;
- `max_stage_attempts: int = 3`, >=1 — Temporal maximum attempts.

### `StageResult`

Внутренний результат StageWorkflow: `stage: str` и `result: Any`. Pydantic-модели/списки сериализуются в JSON. В output-файл записывается только `result`, без обёртки StageResult.

### `StageError`

- `stage`, `code`, `message` — обязательные непустые строки;
- `evidence: list[str]`;
- `recovery: str | None`;
- `retryable: bool = false`.

`StageFailure` оборачивает эту модель в Python-исключение. `retryable` не настраивает Temporal автоматически.
