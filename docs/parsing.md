# Исполнение парсеров

Код: `src/parser_agent/parsing/grok.py`, `pipeline.py`; общий выбор — `evaluation.py`.

## Выбор исполнителя

`evaluation.execute_parser(parser, raw)` выбирает:

- `kind=pipeline` → `pipeline.execute_pipeline(parser.stages, raw)`;
- `kind=grok` → patterns превращаются в `name→definition`, затем `grok.execute_parser(layers, patterns, raw)`.

Результат нормализуется как `ParserResult`.

# Grok

## Компиляция выражения

Синтаксис ссылки:

```text
%{NAME}
%{NAME:capture}
```

`NAME` допускает `A-Za-z0-9_`; capture начинается с буквы/подчёркивания и продолжается буквами/цифрами/подчёркиваниями.

1. Определения образуются из пустого глобального `GROK_PATTERNS` и переданного `patterns`.
2. Ссылки рекурсивно раскрываются максимум 20 итераций.
3. `%{NAME}` становится non-capturing group `(?:definition)`.
4. `%{NAME:capture}` становится `(?P<capture>definition)` в синтаксисе библиотеки `regex`.
5. Неизвестное имя → `ValueError("unknown_grok_pattern:NAME")`.
6. Отсутствие ссылок → компиляция итогового regex.
7. Циклы/глубина больше 20 → `grok_reference_depth_exceeded`.

Встроенных имён нет. INT, IPV4, MONTH, WORD и другие должны быть переданы в patterns.

## Исполнение одного паттерна

`run_grok` использует `compiled.fullmatch(value, timeout=1)`.

Успех:

- `ok=true`;
- captures содержат только groupdict values, отличные от None;
- `matched` — всё совпавшее значение;
- residual пуст;
- error=null.

Ошибки компиляции, timeout и no_match возвращаются как `ok=false`; исходный input становится residual. Исключение наружу не требуется для обычного mismatch.

`execute_pattern` дополнительно позволяет передать просто имя из patterns: оно преобразуется в `%{NAME}`.

## Исполнение слоёв

Для первого слоя:

```text
source обязан быть raw
value = исходный RAW
```

Для последующего слоя `source` обязан быть capture, полученным **непосредственно предыдущим слоем**. Проверка делается на captures предыдущего результата, а не на всей накопленной истории.

На каждом слое:

1. Проверяется source.
2. Выполняется fullmatch текущего value.
3. В trace добавляются layer, input и полный результат.
4. При ошибке возвращаются ранее накопленные captures, trace, failed_layer, residual и error.
5. Captures результата добавляются в общий dict через `update`; одинаковое имя перезаписывается более поздним слоем.
6. Если есть следующий слой, его source должен находиться среди captures именно текущего результата.
7. Новый value — выбранный capture.

Поскольку каждый слой использует fullmatch, успешный последний residual пуст. Итоговый `ok = not value`.

## Проверка определений и примеров

`validate_patterns`:

- компилирует каждый паттерн;
- требует непустые positive/negative examples;
- исполняет fullmatch каждого примера;
- positive обязан совпасть, negative обязан не совпасть;
- возвращает список issues.

Независимый `verification.run` вызывает `validate_patterns` для всех Grok definitions нового кандидата. Модель также обязана проверять кандидата через execute/evaluate tools; `save_grok_pattern` отдельно валидирует атом перед записью.

# Общая проверка результата

`grok.validate_result(parser_result, record_schema, constraints)` используется и для Grok, и для pipeline.

## Parser status

Если `parser_result.ok=false`, добавляется `parser:<error или failed>`. Даже при этом проверяются остальные поля, чтобы собрать максимум замечаний за один вызов.

## Required и типы

Поля `raw` и `residual` пропускаются: raw не обязан быть capture, residual проверяется отдельно. Перед required-проверками static-поле с отсутствующим capture может быть материализовано из `FieldConstraint.equals` во временную validation-копию captures; исходный ParserResult при этом не изменяется.

Для остальных:

- required + value None/пустая строка → `missing_required_field`;
- отсутствующее optional поле допустимо;
- если `type.lower()` содержит `int`, вызывается `int(value)`;
- тип начинается с `ip` или содержит `ipv4` → `ipaddress.ip_address(value)`;
- `pri` обязан быть 0..191;
- `src_port`, `dst_port` и любое `*_port` обязаны быть 0..65535.

Проверка типов основана на имени/type строки, а не на универсальной JSON Schema coercion.

## FieldConstraint

### `equals`

Если equals не None и capture существует, значение сравнивается со `str(equals)`. Отсутствующее поле эта проверка сама не делает обязательным.

### `allowed_when`

Если проверяемое поле присутствует, каждое condition field должно иметь одно из разрешённых значений. Иначе добавляется `forbidden_field`.

### `required_when`

Если **все** условия `captures.get(name) in allowed` истинны, поле обязано быть присутствующим и непустым.

### Residual

Любой непустой residual добавляет `nonempty_residual`.

Возвращается `{"ok": not issues, "issues": issues, "captures": captures}`.

# Pipeline

## Общий порядок стадий

1. Stages не должны быть пустыми — это также проверяет ParserDefinition.
2. Имя stage должно быть уникальным.
3. Первая stage использует `source=raw`.
4. Следующая source имеет вид `stages.<имя_непосредственно_предыдущей>.fields.<field>`.
5. Field должно существовать и быть строкой в fields предыдущей стадии.
6. Выполняется codec через `try_parse`.
7. Пересечение уже накопленных captures и новых fields запрещено: `stage_field_collision`.
8. После успеха captures обновляются, а context заменяется fields текущей стадии.
9. Любой residual стадии приводит к ошибке `nonempty_stage_residual`.
10. Trace сохраняет stage, codec, source, status, fields_extracted, error.

В отличие от Grok `captures.update`, pipeline отклоняет одинаковые имена полей на разных стадиях.

## `try_parse`

### Grok

Params обязаны содержать ровно `pattern` и `patterns`. Вызывается одиночный `execute_pattern`; captures превращаются в fields.

### CEF

Params обязаны быть пустыми.

Формат:

```text
CEF:<version>|<device_vendor>|<device_product>|<device_version>|<signature_id>|<name>|<severity>|<extension>
```

- Ожидаются семь неэкранированных `|`.
- Разделитель `\|` не разбивает header.
- Экранирование поддерживает `n`, `r`, `=`, `\`, `|`, `"`; неизвестная escape-пара сохраняет обратный slash.
- Extension читает `key=value`, включая quoted values и escape.
- Повторный extension key запрещён.
- Collision header/extension запрещён.
- Возвращаются `cef_version` и шесть стандартных полей плюс extension.

### CSV

Используется `csv.reader` на одной строке. Поддерживаются:

- `delimiter`, `quotechar`, `escapechar`;
- `doublequote`, `skipinitialspace`, `strict`;
- `label_separator`;
- `positional_prefix`, `positional_names`, `field_names`;
- `strip_keys`, `strip_values`;
- `allow_positionals`, `allow_empty_keys`, `allow_empty_fields`;
- `expected_columns`;
- `duplicate_policy=error|first|last`.

Неизвестные params и неверные типы отклоняются. Label separator создаёт именованное поле; иначе имя получается из positional names/field names/prefix. Дубликаты обрабатываются выбранной политикой.

### KV

Использует тот же однострочный reader, но разделители пар и key/value различны:

- `pair_separator`, `key_value_separator`;
- quoting как CSV;
- positional settings;
- strip/allow rules;
- `allow_empty_values`;
- `expected_pairs`;
- duplicate policy.

По умолчанию позиционные значения без key/value separator запрещены.

## `probe_format`

Детерминированно пробует:

1. CEF с пустыми params;
2. CSV с delimiter=`,`, quotechar=`"`, label_separator=`:`, strip_values=true;
3. KV с pair_separator=`,`, key_value_separator=`:`, quotechar=`"`, allow_positionals=true, strip_values=true.

CSV/KV становятся кандидатами только при успехе и более чем одном поле. Возвращаются candidates и evidence либо ошибки. Проба не доказывает семантическую правильность разбора.

# Оценка observations

Grok и pipeline evaluate_observations:

1. исполняют каждый RAW;
2. вызывают общую validate_result;
3. добавляют capture_mismatch для expected;
4. возвращают список результатов и общий ok.

Baseline использует собственные observations/schema/constraints. Ожидаемые captures прежних evidence восстанавливаются только если они присутствуют в переданном ParserBaseline; `registry.baseline` создаёт observations без expected.
