# Изолированный запуск одного этапа

## Назначение

`parser-agent-stage` запускает ровно одну activity через `StageWorkflow` и записывает её результат в JSON-файл. Это не прямой Python-вызов: работают Temporal history, retries, activity context, tools, worker logging и progress query.

Полный `ParserAgentWorkflow` при этом не запускается и не выполняет следующие этапы.

## Подготовка

```bash
docker compose up -d
uv run parser-agent-worker
```

Worker регистрирует одновременно `ParserAgentWorkflow` и `StageWorkflow`, а также все 18 activities. Клиент и worker должны использовать одинаковые `TEMPORAL_ADDRESS`, namespace и task queue из `.env`.

## Команда

```bash
uv run parser-agent-stage <activity-name> \
  --input <arguments.json> \
  --output <result.json>
```

Пример детерминированного decision без LLM:

```bash
uv run parser-agent-stage decision.run \
  --input examples/stages/decision.json \
  --output output/decision.json
```

Пример evidence analysis с настоящей моделью:

```bash
uv run parser-agent-stage interpretation.run \
  --input examples/stages/interpretation.json \
  --output output/interpretation.json
```

Родительская директория output создаётся автоматически. Файл пишется в UTF-8 с отступами и переводом строки.

## Формат input

Input — JSON-объект, где ключи являются **именами аргументов activity**. Позиционный порядок не используется.

```json
{
  "observation": {
    "raw": "hello world",
    "source": {},
    "target": "research"
  },
  "previous_analysis": null,
  "review": null
}
```

Опциональные аргументы можно опустить: StageWorkflow подставляет `null`. Обязательные аргументы нужно указать. Неизвестные имена и отсутствующие обязательные аргументы завершают workflow с ошибкой до вызова activity.

Pydantic TypeAdapter восстанавливает вложенные контракты, включая списки `CandidateEvidence` и optional baseline/review.

## Формат output

В output записывается **сам результат activity**, без обёртки `StageResult` и без технических логов.

Например, decision:

```json
{
  "kind": "new_family",
  "family_id": null,
  "revision": null,
  "baseline": null,
  "reason": "No existing candidate is available"
}
```

Для `execution.run` результатом является JSON array. Для остальных этапов — JSON object соответствующего контракта.

CLI в stdout печатает только stage и абсолютный путь к файлу. Логи идут в stderr.

## Использование результата как входа следующего этапа

Output специально является чистым объектом результата. Например, содержимое `output/interpretation.json` нужно вставить как значение аргумента `interpretation` во вход `search.run`:

```json
{
  "observation": {
    "raw": "hello world",
    "source": {},
    "target": "research"
  },
  "interpretation": "<здесь объект из output/interpretation.json, а не строка>"
}
```

Аналогично:

- output search → аргумент `candidates` для execution;
- один элемент output execution → аргумент `evidence` для coverage.bind при coverage issues; его output → список evidence для decision;
- при отсутствии binding output execution напрямую → аргумент `evidence` для decision;
- output decision → аргумент `decision` для specification;
- output specification → аргумент `specification` для construction/verification;
- output construction → `candidate` для verification;
- output verification → `verification` для revision;
- output revision → `plan` для registry.save;
- output registry.save → `stored` для acceptance.create.

Реестр и model configuration остаются общими через worker `.env`. Изолированный запуск не означает отсутствие побочных эффектов: model stages вызывают внешнюю LLM, registry.save пишет ревизию, acceptance пишет research/evidence.

## Доступные этапы и аргументы

Все аргументы обязательны, кроме помеченных «optional».

| Activity | Имена аргументов | Тип результата |
|---|---|---|
| `interpretation.run` | `observation`; optional `previous_analysis`, `review` | InitialInterpretation |
| `search.run` | `observation`, `interpretation` | CandidateSet |
| `execution.run` | `observation`, `interpretation`, `candidates` | array CandidateEvidence |
| `coverage.bind` | `observation`, `interpretation`, `evidence` (один CandidateEvidence) | CandidateEvidence |
| `decision.run` | `observation`, `interpretation`, `evidence` | ResearchDecision |
| `decision.from_reuse_review` | `request`, `review` | ResearchDecision |
| `decision.classify` | `decision`, `candidate`, `specification`; optional `baseline` | ResearchDecision |
| `registry.baseline` | `reference` | ParserBaseline |
| `specification.run` | `observation`, `interpretation`, `decision`; optional `previous_specification`, `review` | SemanticSpecification |
| `construction.run` | `observation`, `analysis`, `specification`, `decision`; optional `baseline`, `previous_candidate`, `previous_verification`, `review` | ParserCandidate |
| `verification.run` | `observation`, `analysis`, `candidate`, `specification`; optional `baseline`, `coverage` с наследуемыми bindings | VerificationReport |
| `verification.reuse` | `observation`, `analysis`, `reference`; optional `coverage` с bindings выбранного кандидата | ReviewRequest |
| `review.run` | `request` | ReviewReport |
| `revision.run` | `observation`, `interpretation`, `decision`, `specification`, `candidate`, `verification` | RevisionPlan |
| `registry.save` | `plan` | StoredRevision |
| `acceptance.reuse` | `reference`, `request` | ResearchOutcome |
| `acceptance.create` | `stored` | ResearchOutcome |
| `acceptance.unknown` | `observation`, `interpretation`, `decision` | ResearchOutcome |

Полный список также показывает:

```bash
uv run parser-agent-stage --help
```

## Прогресс и Temporal UI

CLI сразу логирует workflow id вида `parser-stage-<activity>-<uuid>`. Каждые две секунды читается query `StageWorkflow.progress` и выводятся изменения current_stage/completed_stages.

В Temporal UI выбирайте workflow type `StageWorkflow` или конкретный workflow id. Вызов activity виден в истории с обычными attempts.

## Ошибки и файлы

- Неизвестная activity отклоняется argparse до запуска.
- Неизвестные/missing аргументы завершают workflow terminal `ApplicationError(non_retryable=true)`.
- Pydantic validation errors завершают workflow ошибкой.
- При ошибке activity output не создаётся и не перезаписывается.
- Если файл с прежним результатом уже существует, ошибка нового запуска оставляет его нетронутым.
- Temporal activity по умолчанию получает 180 секунд start_to_close и три attempts, как в основном workflow. При необходимости `StageRequest.activity_timeout_seconds` и `max_stage_attempts` переопределяют эти значения через CLI Settings.

Изолированный StageWorkflow не добавляет внешний repair loop: выполняется только логика выбранной activity и её внутренние ReAct/final-response limits.

Это debug/development surface. Whitelist включает `registry.save` и acceptance для ручного тестирования, поэтому вызов этих этапов напрямую может обойти обычную последовательность verification/review. Не используйте StageWorkflow как production API без отдельной авторизации и policy checks.
