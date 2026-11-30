# Документация parser-агента

Комплект описывает текущую реализацию, а не целевой проект. Если код и документ расходятся, источником истины является код; расхождение нужно устранить.

## Порядок чтения

1. [Архитектура и сквозной сценарий](architecture.md) — Temporal, ReAct, граф этапов, ветвления и границы ответственности.
2. [Контракты данных](contracts.md) — все Pydantic-модели, обязательность, производители и потребители.
3. [Инструменты модели](tools.md) — точные сигнатуры, результаты, побочные эффекты и доступ по этапам.
4. [Этапы](#этапы) — отдельная страница на каждую activity.
5. [Исполнение парсеров](parsing.md) — Grok, JSON, XML, CEF, LEEF, CEE, CSV, KV, syslog, Base64/percent transforms, pipeline, схема полей и ограничения.
6. [Эксплуатация](operations.md) — настройка, worker, CLI, логи, прогресс, SQLite, embeddings, повторы и ограничения.
7. [Аудит переноса исходного parser-агента](migration-audit.md) — восстановленные возможности, намеренные отличия и оставшиеся пробелы.
8. [Изолированный запуск этапа](stage-runner.md) — StageWorkflow, входные JSON, output-файлы и все аргументы activities.
9. [Реальная Cisco ASA-цепочка](example-asa.md) — все поля фактических outputs и ссылки на JSON каждого этапа.
10. [Phoenix tracing и tokens](phoenix.md) — LLM/CHAIN/TOOL spans, фактический usage, приватность и локальный Phoenix.

## Этапы

| Порядок | Activity | Документ | Тип выполнения |
|---|---|---|---|
| 1 | `interpretation.run` | [Интерпретация](stages/01-interpretation.md) | ReAct + LLM + tools |
| 2 | `search.run` | [Поиск кандидатов](stages/02-search.md) | Детерминированный код + БД/embeddings |
| 3 | `execution.run` | [Исполнение кандидатов](stages/03-execution.md) | Детерминированный код + БД |
| 3a, условно | `coverage.bind` | [Семантическая привязка coverage](stages/03a-coverage.md) | ReAct + детерминированная проверка + БД reads |
| 4 | `decision.run` | [Выбор решения](stages/04-decision.md) | Детерминированный код |
| 4a, условно | `research.run` | [ReAct baseline research](stages/04a-research.md) | ReAct + LLM + read/execute/evaluate tools |
| 5, условно | `registry.baseline` | [Загрузка baseline](stages/05-baseline.md) | Детерминированный код + БД |
| 6 | `specification.run` | [Семантическая спецификация](stages/06-specification.md) | ReAct + LLM + tools |
| 7, до 3 раз | `construction.run` | [Конструирование](stages/07-construction.md) | ReAct + LLM + tools |
| 8, до 3 раз | `verification.run` | [Независимая проверка](stages/08-verification.md) | Детерминированный код |
| 8a, для reuse | `verification.reuse` | [Проверка reuse](stages/08-verification.md) | Детерминированный код + БД |
| 8b | `review.run` | [Независимый review](stages/08-verification.md#независимый-review) | Отдельный ReAct + read/execute tools |
| 9 | `revision.run` | [Планирование ревизии](stages/09-revision.md) | Детерминированный код |
| 10 | `registry.save` | [Сохранение ревизии](stages/10-registry-save.md) | БД + embeddings |
| 11 | `acceptance.reuse` / `create` / `unknown` | [Формирование результата](stages/11-acceptance.md) | Детерминированный код + БД |

`registry.baseline` вызывается только для `extend_layer` и `new_variant`, включая baseline, выбранный ReAct `research.run`. Для `reuse` и `unknown` этапы спецификации, конструирования, проверки и сохранения пропускаются. Actionable ResearchProposal заменяет specification+construction на текущей итерации, но не verification/review/classify/save.

## Основные утверждения о системе

- Модель не сохраняет ревизии напрямую.
- Модельные этапы используют native LangChain tools и получают фактические `ToolMessage`.
- Результат работы инструмента не считается финальной проверкой: после конструирования всегда выполняется независимая `verification.run`.
- Поисковый score только ранжирует кандидатов; решение `reuse` принимается после фактического исполнения, coverage/binding, повторной verification, anchor coherence и independent review.
- Все межэтапные данные типизированы контрактами с `extra="forbid"`.
- Workflow не выполняет сеть, файлы, SQLite, часы или случайные операции напрямую.
- Любой новый или изменённый парсер проходит максимум три repair iterations `construction → verification → review`; общий budget — восемь model invocations.
- Технические логи не включают аргументы tools, RAW, ответы модели и секреты.

## Связь с кодом

- Точка оркестрации: `src/parser_agent/workflow.py`.
- Модельный runner: `src/parser_agent/llm.py`.
- Каталог и наборы tools: `src/parser_agent/tools.py`.
- Composition root: `src/parser_agent/runtime.py`.
- Контракты: `src/parser_agent/contracts.py`.
- Хранение: `src/parser_agent/registry.py`, `src/parser_agent/indexing.py`.
- Парсеры: `src/parser_agent/parsing/grok.py`, `src/parser_agent/parsing/pipeline.py`.
