# Phoenix: полный tracing и токены

## Назначение

Phoenix хранит рабочие traces agent-а: activities, agent calls, model messages, tools, ошибки и фактический token usage. При включённом `PHOENIX_ENABLED=true` содержимое включает **полные inputs/outputs и RAW**.

Это уже не privacy-minimal tracing. Phoenix может содержать чувствительную телеметрию, имена, адреса и секреты, находящиеся в самих логах. Используйте только контролируемый контур и применяйте retention/access policy.

## Запуск

```bash
docker compose up -d phoenix
```

UI: **http://127.0.0.1:6006**. Phoenix доступен только на loopback. Named volume `phoenix-data` хранит SQLite `/mnt/data/phoenix.db`.

`.env.example`:

```dotenv
PHOENIX_ENABLED=true
PHOENIX_PROJECT=parser-agent
PHOENIX_COLLECTOR_ENDPOINT=http://127.0.0.1:6006
```

При отсутствии `PHOENIX_ENABLED` tracing выключен. Для authenticated remote Phoenix используется `PHOENIX_API_KEY`; remote production требует TLS, авторизацию и явного решения об экспорте содержимого.

## Транспорт

`phoenix.otel.register` использует OTLP/HTTP `protocol=http/protobuf`, batch=True. Endpoint:

```text
PHOENIX_COLLECTOR_ENDPOINT + /v1/traces
```

Суффикс не дублируется. Auto-instrumentation выключена: используются явные spans с контролируемой схемой.

## Spans и содержимое

### Activity

`activity.<activity_name>` — CHAIN-span через Temporal interceptor.

- `input.value`: полные именованные аргументы activity, включая вложенные Pydantic-контракты и RAW;
- `output.value`: полный результат или StageError/exception;
- workflow/run/activity/attempt/stage metadata.

### Agent

`agent.<stage>` — CHAIN-span на agent invocation.

- `input.value`: system prompt и полный вход этапа;
- `output.value`: типизированный результат;
- модель и Temporal metadata.

### LLM

`llm.chat_completion` — отдельный span на каждый model response:

- `input.value`: все сообщения, доступные callback;
- `llm.input_messages.{i}.message.role/content`;
- tool calls во входных сообщениях;
- `output.value`: фактический model output;
- `llm.output_messages.{i}.message.role/content/tool_calls`;
- model/provider/invocation parameters;
- фактические token counts и details;
- workflow/stage/activity/attempt.

LLM-spans являются дочерними к текущему agent CHAIN-span. Activity spans на event loop и model spans внутри sync thread связываются по workflow metadata; не предполагается, что вся workflow является одним trace.

### Tool

`tool.<name>` — TOOL-span на middleware call:

- `input.value`: полные аргументы вызова;
- `output.value`: фактический ToolMessage/result;
- tool.name и Temporal/stage metadata.

Никакого обрезания результата только ради Phoenix не происходит. Размеры payload нужно учитывать при production batch/export.

## Токены

Используются:

1. LangChain `UsageMetadataCallbackHandler` для агрегированного activity log по модели;
2. `PhoenixUsageCallbackHandler` для usage каждого LLM-span.

Атрибуты:

- `llm.token_count.prompt`;
- `llm.token_count.completion`;
- `llm.token_count.total`;
- `llm.token_count.prompt_details.cache_read`;
- `llm.token_count.prompt_details.cache_write`;
- `llm.token_count.completion_details.reasoning`.

Модель запускается с `streaming=True, stream_usage=True`, чтобы запросить usage chunk. Поддерживаются AIMessage.usage_metadata и OpenAI-style `llm_output.token_usage`.

Если provider не возвращает usage, выставляется `telemetry.token_usage_reported=false`; отсутствующие counts не создаются. Это unknown, а не ноль и не оценка. Total=prompt+completion вычисляется только при известных обеих частях и отсутствующем total.

Для workflow суммируются LLM-spans с одинаковым `telemetry.workflow_id`. Agent invocations, graph steps и LLM calls — разные метрики.

Цены и `llm.cost.*` не вычисляются без отдельной прайс-таблицы провайдера.

## Маскирование учётных данных

Даже при полном содержимом маскируются рекурсивно ключи:

- `api_key`, `apikey`;
- `authorization`;
- `password`, `secret`, `credentials`;
- `access_token`, `refresh_token`, `id_token`, `client_secret`.

Bearer-значения в тексте заменяются на `[REDACTED]`. Token counts не маскируются.

Это защищает явные поля учётных данных, но **не может гарантировать обнаружение секретов внутри произвольной RAW-строки**. Поэтому полный Phoenix tracing предназначен для контролируемого private/local контура.

## Ошибки

LLM/activity spans могут содержать полные exception details в `output.value`/`exception.message`. Обычные Python activity logs при этом остаются компактными и не печатают input payload. Это два разных канала с разной политикой содержимого.

## Проверка

`tests/test_phoenix.py` проверяет:

- фактические prompt/completion/total;
- cache/reasoning details и OpenAI fallback;
- missing usage;
- полный LLM input/output;
- полные tool arguments/results;
- recursive credential redaction;
- отсутствие потери token counts при маскировании.

Для реальной проверки используется model stage, `force_flush` и чтение spans через Phoenix API. Создание callback без фактической доставки не считается успешной интеграцией.
