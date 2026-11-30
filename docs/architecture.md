# Архитектура и сквозной сценарий

## Основной инвариант

Парсер считается подходящим только при одновременном выполнении:

```text
синтаксическое исполнение
+ output contract
+ покрытие наблюдаемых значений
+ регрессия baseline при наличии
+ независимый review
```

Пустой residual сам по себе не является основанием для reuse или сохранения. Независимая verification также вычисляет extraction-quality issues: opaque analysis без observed required/optional trust anchors, broad-capture без observed роли и вложенную структуру терминального значения >25% RAW. Stable identifiers дополнительно проходят positive/negative execution probe, а Family dispatch сверяется с полным anchor или доказанным constrained alias.

## Уровни

1. **Temporal workflow** — детерминированный порядок, ветвления, лимиты и repair routing.
2. **Activities** — БД, сеть, модель, Grok/pipeline и другие побочные эффекты.
3. **ReAct agents** — analysis, semantic coverage binding, baseline research, specification, construction и независимый review с native tools.
4. **Детерминированная evaluation** — offsets, materialized record, coverage, constraints, diff и evidence.

Workflow не выполняет I/O напрямую. Все activities синхронные и работают через ThreadPoolExecutor. Worker использует Pydantic converter и ActivityLoggingInterceptor.

## Граф

```mermaid
flowchart TD
    A[interpretation.run] --> S[search.run]
    S --> E[execution.run]
    E --> CB{coverage issues без validation errors?}
    CB -->|да| CBA[coverage.bind]
    CB -->|нет| D[decision.run]
    CBA --> D
    D -->|unknown| U[acceptance.unknown]
    D -->|reuse| VR[verification.reuse]
    VR --> RR[review.run]
    RR -->|accepted| AR[acceptance.reuse + evidence]
    RR -->|rejected| DR[decision.from_reuse_review]
    D -->|research| RES[research.run]
    RES -->|unknown| U
    RES -->|proposal| RB[registry.baseline если указан]
    RB --> V
    D -->|new/extend/variant| B{Нужен baseline?}
    DR --> B
    B -->|да| BL[registry.baseline]
    B -->|нет| SP
    BL --> SP[specification.run]
    SP --> C[construction.run]
    C --> V[verification.run]
    V -->|specification issues| SP
    V -->|parser issues| C
    V -->|ok| R[review.run]
    R -->|analysis issues| A
    R -->|specification issues| SP
    R -->|parser issues| C
    R -->|accepted| DC[decision.classify]
    DC --> RP[revision.run]
    RP --> RS[registry.save]
    RS --> AC[acceptance.create + evidence]
```

## Evidence analysis

LLM возвращает `ObservedValue` без самостоятельно вычисленных offsets. Для каждого значения указываются:

- exact value;
- proposed_name;
- meaning;
- confidence;
- parser_requirement.

Runner отклоняет observed value, которого нет в RAW. После Pydantic/semantic validation `confirm_analysis` вычисляет все вхождения обычным string search и заполняет `ValueOccurrence.start/end`. Повторные вхождения устанавливают `ambiguous_location=true` на конкретном значении, но не блокируют доказанный capture.

`stable_identifiers` отделены от произвольных identifiers. Только они участвуют в генерации нового family id; динамические IP/ports/hashes туда не должны попадать.

## Candidate evaluation

`execution.run` для каждого кандидата создаёт:

- ParserResult с CaptureSpan provenance;
- materialized record;
- CoverageReport;
- validation_issues отдельно от coverage issues;
- matched;
- объединённые issues.

Materialized record включает captures, RAW и static `equals`. Dynamic-поле должно происходить из capture. Static-поле без capture допустимо только с equals. Internal captures — это source следующего Grok-слоя или pipeline-стадии; остальные captures обязаны быть в record_schema.

Provenance для decoded sources строится через композицию ProvenanceSegment maps: каждый stage отображает input offsets в предыдущую лексему, затем через parent transforms в исходный RAW. Простое прибавление parent offset к decoded value запрещено; при отсутствии карты возникает `missing_source_map`. Source field может быть перезаписан следующей стадией после чтения, другие collisions отклоняются.

Сначала coverage сравнивает same-named observed values с record. При coverage issues, но успешном parser/output validation вызывается `coverage.bind`: модель предлагает exact/contains/decomposes связи, а runner проверяет фактические значения, schema и required. Одно record field не доказывает несколько observed values; decomposition требует всех различных компонентов. При parser failure или validation issues binding не вызывается.

Без доказанного покрытия кандидат не может быть reuse, даже если catch-all оставил пустой residual. При reuse bindings передаются в verification.reuse, заново проверяются после исполнения и попадают reviewer в VerificationReport. При создании variant/extension workflow также передаёт bindings выбранного baseline в verification.run, чтобы нормализации вроде `<132>` → `132` не терялись. Bindings с target fields вне новой schema отбрасываются; дальше direct coverage либо оставшиеся relations обязаны доказать значение заново.

## Два решения на разных фазах

`decision.run` выбирает предварительную ветку до конструирования. `extend_layer` на этой фазе — гипотеза. Если один parser успешно исполнен, имеет доказанное coverage и только required_output_contract_mismatch, выбирается new_variant с baseline даже при unrelated uncertainties; прочие coverage failures этого обхода не имеют. Ясный одиночный candidate без uncertainties может использовать legacy new_variant/extend_layer/new_family. Остальные несовпадения направляются в ReAct `research.run`: никаких static-token сопоставлений или highest-score baseline. ResearchProposal содержит decision/specification/candidate либо только unknown. Runner проверяет baseline в SQLite, соответствие decision/reference и дословную RAW. Proposal заменяет specification+construction на одной итерации; затем обязательны verification/review/classify/save, а parser repairs возвращаются в construction.

После успешной verification/review `decision.classify` сравнивает кандидата с baseline:

- одно изменённое Grok pattern definition при неизменных layers/schema/constraints → `extend_layer`;
- один изменённый layer при неизменных patterns/schema/constraints → `extend_layer`;
- одна локально изменённая pipeline stage → `extend_layer`;
- изменения schema/constraints или более широкий diff → `new_variant`;
- отсутствие baseline → `new_family`.

Так TCP/UDP → ICMP является расширением только при изменении одного атома и успешной регрессии. Изменение структуры ICMP с type/code или schema/constraints может стать new_variant.

## Independent review

Reviewer — отдельный ReAct invocation без истории конструктора. Он получает ReviewRequest и read/execute/evaluate tools, но не save_grok_pattern и не сохранение Family.

Review применяется и к новому кандидату, и к reuse. Он не может принять кандидата при `verification.ok=false`, принять с issues или отклонить без issues — это проверяется runner.

ReviewIssue.area направляет следующую итерацию:

- analysis/candidate_selection → interpretation и повторная оценка;
- specification → specification;
- parser → construction.

Детерминированные verification issues с source/observed contract, unmaterialized dynamic field и unproven optional field сразу создают specification repair, не дожидаясь reviewer. После rejected alias reuse bound observed names вне старой schema заранее запускают specification до первого construction, чтобы не расходовать отдельный поздний repair цикл.

## Лимиты

- Temporal: по умолчанию 180 секунд start_to_close и 3 attempts на activity; значения передаются через workflow input args из Settings;
- coverage.bind: не более двух кандидатов с наибольшими scores на один evaluation;
- LangChain recursion: 30 на один agent invocation;
- финальный JSON: 3 ответа;
- repair: 3 итерации construction/verification/review;
- общий budget: 8 модельных activity invocations на workflow, включая coverage.bind; на каждом model response attempt отправляется heartbeat с именем этапа и номером попытки, без RAW.

Превышение лимитов не создаёт ревизию. Ошибки Temporal/инфраструктуры не следует путать со штатным `ok=false`.

## Content-addressed revisions

`revision_id` вычисляется как SHA-256 canonical JSON с `ensure_ascii=False`, `sort_keys=True` и компактными separators. Входят parser, specification, record_schema, family_description и parser_description. Evidence, verification, family_id и номер revision не входят. RevisionPlan отклоняет supplied id, не соответствующий содержимому.

Registry сохраняет revision_id и unique index. Перед INSERT нового parser выполняется cross-family negative check: start/middle/end evidence (до 3) каждой другой Family проходят execute_parser и полный validate_result. Совпадение возвращает `cross_family_match` без сохранения. Regex-вычисление и snapshot семейств/ревизий/representative evidence создаются вне write-lock. В BEGIN IMMEDIATE snapshot сравнивается; повторная проверка выполняется только при его изменении, поэтому конкурентный writer не обходит gate, а обычная вставка не держит lock во время regex. Совпадение hash возвращает unchanged и существующий номер revision, а для acceptance объединяет evidence. Одинаковый `(family_id, revision)` с другим content отклоняется; hash в другой Family — `revision_id_family_mismatch`. Старые записи с NULL получают вычисленный id при чтении без backfill.

## Evidence ledger

`parser_families.evidence_json` остаётся доказательством создания ревизии. `parser_evidence` хранит каждое успешное создание/reuse отдельно:

- family_id, parser_revision;
- SHA-256 raw_hash;
- полный raw;
- research_id;
- VerificationReport в coverage_json;
- created_at.

Ключ `(family_id, parser_revision, raw_hash)` делает повтор идемпотентным. Полный ledger сохраняется для аудита, а `registry.baseline` объединяет исходную evidence и ledger, но возвращает не более 100 равномерно распределённых записей с первой и последней. Это предотвращает превышение Temporal payload limit на зрелом реестре.

## Наблюдение

`WorkflowProgress` содержит текущий этап, все завершённые activities, decision и repair_iteration. CLI опрашивает query каждые две секунды. Worker пишет каждую Temporal attempt; tools middleware пишет имя/status/duration. RAW, аргументы, ответы модели и секреты в технические логи не добавляются.
