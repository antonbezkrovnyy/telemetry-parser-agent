# 9. Планирование ревизии — `revision.run`

Код: `src/parser_agent/activities/revision.py`.

## Назначение

Превратить успешно проверенного кандидата в полный `RevisionPlan`, назначить Family и номер ревизии, собрать evidence. Этап не обращается к БД и ничего не сохраняет.

## Вход и выход

```python
RevisionActivity().run(
    observation: RawObservation,
    interpretation: InitialInterpretation,
    decision: ResearchDecision,
    specification: SemanticSpecification,
    candidate: ParserCandidate,
    verification: VerificationReport,
) -> RevisionPlan
```

## Барьер проверки

Если `verification.ok=false`, выбрасывается `StageFailure(code=unverified_candidate)`. В обычном workflow такой вход невозможен из-за предшествующей проверки; барьер защищает от прямого/будущего вызова.

## Family ID

### Существующая Family

Если `decision.family_id` задан, он используется без изменений. Это путь `extend_layer` и `new_variant`.

### Новая Family

Иначе формируется детерминированный идентификатор:

```python
identity = "|".join(sorted(interpretation.stable_identifiers)) or specification.essence
```

1. Identifiers сортируются и соединяются `|`.
2. Если identifiers пусты, identity = essence.
3. Строка нормализуется NFKD, не-ASCII символы отбрасываются.
4. После casefold всё кроме `a-z0-9` заменяется на `-`.
5. Крайние дефисы удаляются, stem ограничивается 64 символами.
6. SHA-256 от исходной identity, первые 12 hex — суффикс.
7. Результат: `<stem>-<digest>`; пустой stem заменяется на `event`.

Идентификатор стабилен при одинаковой identity. Используются только `stable_identifiers`; промпт прямо запрещает включать туда IP, timestamps, ports и hashes. При их отсутствии используется essence с digest.

## Номер ревизии

```python
revision = (decision.revision or 0) + 1
```

- `new_family` без revision → 1;
- extend/new_variant → следующий номер после выбранного baseline.

Реестр на этом этапе не опрашивается. Если такая ревизия уже существует с другим содержимым, ошибку обнаружит `registry.save`.

## Content-addressed `revision_id`

После сборки плана model validator вычисляет SHA-256 от canonical JSON (`ensure_ascii=False`, `sort_keys=True`, separators `(',', ':')`) со следующими полями:

- parser;
- specification;
- record_schema;
- family_description;
- parser_description.

`family_id`, номер revision, evidence и verification в hash не входят. Подставленный извне `revision_id`, не совпадающий с вычисленным, отклоняется как `revision_id_content_mismatch`. План всегда получает 64 lowercase hex id до registry.save.

## Evidence

```python
[observation.raw, *(item.raw for item in candidate.observations)]
```

Сохраняется порядок и удаляются дубликаты через `dict.fromkeys`. Исходный RAW гарантированно первый уникальный элемент. Evidence baseline автоматически не добавляется; только наблюдения текущего кандидата и исходная запись.

## Содержимое плана

- parser — из кандидата;
- specification — полная, из этапа спецификации;
- record_schema — именно `specification.record_schema`;
- family_description и parser_description — из кандидата;
- verification — успешный отчёт текущей итерации.

## Ошибки и наблюдение

Кроме барьера возможны только ошибки контрактов/вычислений. Temporal применяет стандартные три attempts. Worker логирует этап без family id и evidence; полный RevisionPlan находится в Temporal history.

## Полный реальный пример

Все фактические результаты цепочки и их поля: [Cisco ASA по этапам](../example-asa.md).
