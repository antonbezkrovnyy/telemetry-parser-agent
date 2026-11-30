# 8. Проверка кандидата и reuse — `verification.*`, `review.run`

## `verification.run`

### Вход

```python
run(
    observation: RawObservation,
    analysis: InitialInterpretation,
    candidate: ParserCandidate,
    specification: SemanticSpecification,
    baseline: ParserBaseline | None = None,
    coverage: CoverageReport | None = None,
) -> VerificationReport
```

### Предварительные проверки

До observations:

- dynamic source ∈ structure.paths;
- каждое observed required/optional value объявлено;
- required_output имеет required=true;
- Grok definitions и positive/negative examples проходят validate_patterns;
- существующие Grok names не конфликтуют по definition.

### Исполнение и materialized record

Для каждого Observation parser заново исполняется. Каждый результат содержит captures, residual, failed_layer, issues и `record`.

Record материализует:

- captures;
- исходный raw;
- static equals, даже если static literal не является capture.

Dynamic-поле без capture и static без capture/equals являются ошибками. Captures, не объявленные в schema, допустимы только как source следующего слоя/стадии.

### Coverage

Для исходного RAW вычисляется CoverageReport. При создании каждое observed required/optional значение должно совпасть с same-named materialized record field. Для reuse и наследуемого variant/extension дополнительно допустимы заранее проверенные [CoverageBinding](03a-coverage.md): exact/contains/decomposes заново применяются к фактическому record. Verification нового candidate получает CoverageReport выбранного baseline через optional `coverage`.

Перед применением inherited bindings отбрасываются те, у которых не все target fields существуют в новой schema или direct materialized value по `observed_name` уже точно совпадает с observed value. Первое удаляет stale aliases после переименования, второе не даёт старому alias конкурировать с direct same-name coverage, но сохраняет необходимые нормализации вроде `<132>` → `132`. Оставшиеся bindings заново проходят value/required checks; если observed value осталось без binding, применяется обычное direct same-name правило. `evaluation["ok"]` пересчитывается после coverage; исходный parser ok не может перекрыть coverage failure.

### Extraction quality

После direct/bound coverage `extraction_quality_issues` проверяет фактический успешный ParserResult:

- `opaque_analysis`: нет ни одного `confidence=observed` значения с `required_output`/`optional_output`; free_text/unknown/hypothesis не образуют trust anchor;
- `broad_capture_without_role`: `.*`, `.+`, `[\s\S]+` и аналогичные broad quantifiers материализуют поле, отсутствующее среди observed values и bound roles;
- `structured_terminal_value`: непустое terminal record value >25% RAW содержит JSON, CEF, CSV, KV или IPv4:port. JSON определяется через `json.loads`, остальные форматы через существующий `pipeline.probe_format`, IP:port через fullmatch.

Специальные raw/residual, значение равное всему RAW и internal captures, используемые как source следующего слоя/стадии, не считаются terminal. Для pipeline Grok stages действует та же broad-capture проверка. Ошибки добавляются в `candidate[].coverage.issues`, дублируются в верхнеуровневом `VerificationReport.issues` с префиксом `extraction_quality:` и делают verification.ok=false. `opaque_analysis` направляется workflow в analysis repair; остальные quality issues — в construction.

### Capture provenance

Каждый ParserResult обязан содержать spans для всех captures. Verification добавляет `missing_capture_span`, `capture_span_out_of_bounds`, `capture_span_byte_mismatch`, `capture_span_value_mismatch`, `capture_span_duplicate` и `capture_span_partial_overlap`. Частичные пересечения и дубликаты отклоняются только для `verbatim=true`; transform maps допускают совпадающие encoded groups. Verbatim value сравнивается только с final capture layer, поэтому parent envelopes не конфликтуют с shadowed payload. Spans попадают в CandidateEvidence и VerificationReport/evidence ledger.

### Payload anchor coherence

После исполнения и coverage для каждого `analysis.stable_identifiers` verification отдельно исполняет candidate на фактическом `observation.raw` и на negative probe, где все вхождения anchor заменены на NUL-символы той же длины. Оба результата проходят `validate_result` с той же record schema и constraints.

- `payload_anchor_missing:<anchor>`: anchor пуст или отсутствует в RAW, исходный результат невалиден, замена невозможна либо negative probe остаётся валидным. Таким образом, совпадение catch-all с любым event id не доказывает привязку к Family.
- `payload_anchor_incoherent:<anchor>`: parser действительно зависит от anchor, но `family_description.dispatch` не содержит ни полный anchor, ни его alias.

Alias допустим только для значения `FieldConstraint.equals`, которое одновременно присутствует в anchor и dispatch и подтверждено `ObservedValue` с теми же `proposed_name=constraint.field`, `value` и `confidence=observed`. Например, `%ASA-4-106100` согласуется с `msg_id 106100` при constraint `msg_id equals 106100`; произвольное совпадение динамического значения или поиск полного anchor в сериализованном Grok не используются.

Gate применяется и к новому candidate, и к reuse после повторного применения coverage bindings. Ошибки входят в верхнеуровневый `VerificationReport.issues` и устанавливают `ok=false`; reviewer не может их перекрыть. Anchor, который не представлен дословно в исходном RAW (например, существует только после decoding), этой проверкой не доказывается и требует уточнения analysis/parser, а не ослабления gate.

### Дополнительные инварианты

- required — в каждом observation;
- optional — хотя бы в одном observation, но не обязательно в каждом;
- static values стабильны;
- expected captures совпадают;
- residual пуст;
- для extend_layer новый candidate со своими schema/constraints исполняется на объединённых historical observations; для new_variant прежний parser — на evidence выбранной ревизии;
- baseline kind обязан совпадать.

## `verification.reuse`

```python
reuse(
    observation: RawObservation,
    analysis: InitialInterpretation,
    reference: CandidateReference,
    coverage: CoverageReport | None = None,
) -> ReviewRequest
```

Reuse имеет собственный детерминированный путь:

1. Загрузить точную ревизию.
2. Восстановить parser, specification и descriptions.
3. Создать Observation из нового RAW. Expected captures не строятся по временным proposed_name: observed coverage является отдельным контрактом и поддерживает bindings.
4. Заново исполнить parser и проверить output contract.
5. Применить `coverage.bindings`, если workflow передал CoverageReport выбранного CandidateEvidence; direct same-name coverage сохраняется.
6. Выполнить positive/negative payload anchor probe и проверить dispatch после bindings, не отклоняя semantic alias преждевременным preflight.
7. Записать новый CoverageReport внутрь `VerificationReport.candidate[].coverage` и вернуть ReviewRequest(reuse=true).

Сохранённый старый VerificationReport не подменяет проверку нового RAW. При rejected/false binding verification.ok=false, и reviewer не может принять reuse.

## Независимый review

`ReviewActivity` создаёт отдельный ReAct agent без истории конструктора. Вход — полный ReviewRequest. У reviewer 11 focused read/execute/evaluate tools, recursion_limit=12 и нет save/web/search tools.

### Фактический системный промпт

```text
Independently review a parser result or a proposed reuse. You did not construct the candidate. Find missing observed semantics, false reuse, catch-all coverage gaps, incorrect static/dynamic classification, unsupported values, optional-field mistakes and baseline regressions. Coverage bindings are evidence claims, not proof: verify their relation against actual values and observed/stored meanings. Different names are acceptable; value-only or ambiguous mappings are not. Only confidence=observed values with required_output/optional_output require deterministic coverage; hypothesis/inferred values remain uncertainties and are not missing-coverage proof by themselves. Baseline observations are historical regression evidence and are expected to differ from the current RAW; never reject solely because baseline and current observations are not identical. Parser scope is exact syntax extraction, not normalization: do not require derived fields, arithmetic relations or semantic consistency gates that are unnecessary for parsing the observed record. Treat opaque_analysis, broad_capture_without_role and structured_terminal_value as deterministic extraction-quality signals to confirm, never override them to rescue a catch-all candidate. Use only the supplied request and the focused read/execution tools to reproduce claims. Do not perform open-ended research, registry exploration or web search. Re-execute the supplied candidate at most once, then return the review with the evidence already available. Never trust prose or search scores. You cannot override a deterministic verification failure and cannot save anything. accepted=true is allowed only when verification.ok=true and every confidence=observed required_output/optional_output value is covered. If rejected, assign every issue to analysis, specification, parser or candidate_selection and provide concrete evidence. Return unknown rather than guessing when evidence is insufficient.
```

### Runner review

Отклоняются:

- accepted=true при verification.ok=false;
- accepted=true с issues;
- accepted=false без issues.

### Маршрутизация

- analysis/candidate_selection → interpretation → search/execution/decision;
- specification → specification;
- parser → construction.

Особый порядок rejected alias reuse: если перепроверенный VerificationReport содержит binding, чьё observed_name отсутствует в старой record_schema, workflow сначала вызывает specification.run с прежней specification и review, затем обнуляет previous candidate/verification и только потом вызывает construction. Это предотвращает поздний отдельный specification repair после первого construction и сохраняет budget для финального review. Прямые same-named значения и отсутствие bindings такого вызова не инициируют.

После accepted нового кандидата `decision.classify` вычисляет окончательный extend_layer/new_variant/new_family по diff. После accepted reuse acceptance записывает evidence ledger. При исчерпании лимитов ревизия не создаётся. Коды `unmaterialized_dynamic_field` и `unproven_optional_field` направляются в specification repair: parser-only repair не может исправить устаревшую schema, скопированную из baseline.

## Полный реальный пример

Все фактические результаты цепочки и их поля: [Cisco ASA по этапам](../example-asa.md).
