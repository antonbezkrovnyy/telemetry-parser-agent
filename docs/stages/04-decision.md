# 4. Выбор решения — `decision.run`

Код: `src/parser_agent/activities/decision.py`.

## Назначение

Детерминированно выбрать одну из пяти веток по интерпретации и фактическим результатам существующих парсеров. LLM и tools на этом этапе не используются. Перед decision workflow при необходимости вызывает [coverage.bind](03a-coverage.md): разные analysis/parser имена могут быть связаны только после проверки фактических record values.

## Вход и выход

```python
DecisionActivity().run(
    observation: RawObservation,
    interpretation: InitialInterpretation,
    evidence: list[CandidateEvidence],
) -> ResearchDecision
```

## Точный порядок правил

Порядок важен: более поздние правила видят только записи, не обработанные ранее.

### 1. Неоднозначность нескольких Family

```python
matched = [item for item in evidence if item.matched]
families = {item.candidate.family_id for item in matched}
```

Если совпало более одной Family, возвращается `kind=unknown` с причиной `Multiple families accepted the same record; manual disambiguation is required`. Это легитимная неоднозначность исследования, а не poison-record исключение.

Совпадение нескольких ревизий одной Family не считается ambiguous. Выбирается первый matched в порядке evidence.

### 2. `reuse`

Если есть matched, возвращается kind=`reuse`, family_id/revision первого matched. Baseline не задаётся. Workflow передаёт CoverageReport выбранного evidence в `verification.reuse`, затем выполняет independent review и только после accepted вызывает `acceptance.reuse`.

### 3. Нет evidence → `new_family`

Если список evidence пуст, возвращается `new_family`. Причины могут быть разными: пустой реестр, пустой поиск после fallback или пропущенные отсутствующие записи. Uncertainties в этом случае не проверяются.

### 4. Доказанный grammar + required-contract conflict → `new_variant`

До общего unknown проверяется один кандидат. Если parser_result.ok=true, validation_issues пусты, хотя бы одно поле покрыто, а все coverage issues имеют код `required_output_contract_mismatch`, выбирается `new_variant` с baseline. Причина: grammar и значения доказаны, но required output contract изменился. Unrelated uncertainties не мешают этой конкретной поправке.

Любой дополнительный coverage code, parser/validation failure, отсутствие покрытых полей или несколько кандидатов отключают это правило.

### 5. Uncertainties → `unknown`

Если кандидаты были исполнены, ни один не совпал и не сработало required-contract правило, то при пустом `interpretation.uncertainties` возвращается `unknown`. Исключение: если у всех candidates `parser_result.captures` пуст, возвращается `new_family` — расширять существующую грамматику нечего, а uncertainties остаются в analysis/feedback. Если хотя бы один capture есть, неопределённость по-прежнему приводит к `unknown`.

### 6. Ровно один неуспешный кандидат

Если `len(evidence) == 1`, проверяются два правила.

#### `new_variant`

```python
candidate.candidate.family_id in interpretation.identifiers
```

Точное строковое равенство family_id одному из identifiers. Возвращаются family_id/revision и `baseline=CandidateReference`. Семантика: общий идентификатор, но другая грамматика.

#### `extend_layer`

Если идентификатор не совпал, но выполняется хотя бы одно:

- `parser_result.captures` непуст;
- `parser_result.failed_layer` непуст;

возвращается `extend_layer` с baseline. Предполагается частичное совпадение существующей грамматики.

### 7. Иначе `new_family`

Несколько неуспешных кандидатов без matched, один кандидат без captures/failed_layer и другие оставшиеся случаи приводят к `new_family` без baseline.

## Таблица последствий

| Kind | family/revision | baseline | Следующий этап |
|---|---|---|---|
| `reuse` | Выбранной ревизии | null | `verification.reuse` → review → `acceptance.reuse` |
| `unknown` | null | null | `acceptance.unknown` |
| `new_family` | null | null | `specification.run` |
| `new_variant` | Существующей Family | CandidateReference | `registry.baseline` → specification |
| `extend_layer` | Существующей Family | CandidateReference | `registry.baseline` → specification |

## Ошибки и ограничения

- Совпадение нескольких Family возвращает `unknown` и сохраняет feedback через acceptance.unknown; Temporal retry для такой легитимной неоднозначности не выполняется.
- Правила используют family_id как возможный event identifier; отдельного сопоставления msg_id с family_id в контракте нет.
- При нескольких несовпавших кандидатах не выбирается «лучший partial»: результатом обычно является `new_family`.
- Пустой `failed_layer` и отсутствие captures не дают основания для расширения.

## Rejected reuse и окончательный diff

`decision.from_reuse_review` превращает отклонённый reviewer reuse в предварительный `extend_layer` с baseline. Это ещё не окончательная классификация.

После успешного construction/verification/review `decision.classify` вызывает детерминированный `classify_change`. Одно изменённое Grok definition, один layer или одна pipeline stage при неизменных schema/constraints дают `extend_layer`; более широкий diff или schema/constraints changes дают `new_variant`; без baseline — `new_family`.

## Наблюдение

После успеха workflow записывает kind в `WorkflowProgress.decision`. CLI показывает его при следующем изменении прогресса. Reason доступен в результате activity через Temporal history.

## Полный реальный пример

Все фактические результаты цепочки и их поля: [Cisco ASA по этапам](../example-asa.md).
