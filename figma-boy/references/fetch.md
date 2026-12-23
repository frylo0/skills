# Выкачка Figma: fetch, fetch-node и bridge

Все пути пишут в `<repo>/.tmp/figma/<task>/` (или в `--tmp-root` / `FIGMA_BOY_TMP_ROOT`):

```
<task>/task.json
<task>/raw/metadata.xml
<task>/raw/<safeNodeId>.get_design_context.txt   # safeNodeId: 34481-252504 (опционально)
<task>/build/document.json
<task>/build/classes.json
```

После выкачки автоматически запускается `build`. В stdout печатается только
компактная JSON-сводка; тела ответов не печатаются. `--task` по умолчанию —
`figma-<safeNodeId>`. URL поддерживает `/design/<fileKey>/...?node-id=...`,
branch-ссылки и `/make/<fileKey>` (нода по умолчанию `0:1`).

Выкачка по умолчанию **ленивая**: качается только `get_metadata` корня, JSX
добирается точечно для выбранных нод. Metadata-only сборка валидна: в
`document.json` есть весь скелет из метаданных (`source: "meta"`,
`hasJsx: false`), `outline`/`find` работают по именам и структуре из метаданных.
Видимых текстов в метаданных нет: `find` по видимому тексту на metadata-only
вернёт `(no matches)` и hint с командами `fetch-node` / `bridge --node-id`.

## 1. Прямой fetch (desktop MCP)

Нужен открытый Figma desktop, Dev Mode, включённый desktop MCP server и
открытый файл.

```bash
python3 opencode/skills/figma-boy/scripts/figma_boy.py fetch \
  --url 'https://www.figma.com/design/FILE/Name?node-id=34481-253368' \
  --task supplier-flow
```

Флаги:

| Флаг | Смысл |
|---|---|
| `--url URL` | ссылка Figma (обязательно) |
| `--task TASK` | slug или путь задачи |
| `--mcp-url MCP_URL` | endpoint MCP (по умолчанию `FIGMA_MCP_URL` или `http://127.0.0.1:3845/mcp`) |
| `--token TOKEN` | bearer-токен (или env `FIGMA_MCP_TOKEN`) |
| `--timeout-ms N` | таймаут запроса, по умолчанию 30000 |
| `--max-nodes N` | максимум нод для eager-раскрытия, по умолчанию 100 |
| `--force` | перекачать существующие raw-файлы (метаданные и ноды) |
| `--expand-all` | legacy eager-режим: скачать JSX корня и рекурсивно sparse-детей |
| `--tmp-root PATH` | папка задач |

Что делает очередь:

- **Ленивый режим (по умолчанию):**
  1. `get_metadata` корня → `raw/metadata.xml`. Если файл уже есть и нет
     `--force`, вызов не ставится (очередь пустая — 0 вызовов).
  2. По завершении — `build` metadata-only документа.
  3. `get_design_context` не вызывается, sparse-дети не раскрываются.
     Существующие `raw/*.get_design_context.txt` в resume не триггерят раскрытие.
- **`--expand-all` (legacy bulk):**
  1. `get_metadata` корня → `raw/metadata.xml`.
  2. `get_design_context` корня → `raw/<safe>.get_design_context.txt`.
  3. Если ответ sparse XML (дерево без JSX), в очередь ставятся
     `get_design_context` его прямых детей **кроме** `vector`, с ограничением
     `--max-nodes`.
  4. По завершении — `build`.

В обоих режимах уже скачанные файлы пропускаются, если нет `--force`.
`--expand-all` — дорогой bulk-фолбэк: десятки последовательных вызовов; включай,
только если реально нужно всё поддерево.

Успех: компактный JSON в stdout с `ok`, `task`, `taskDir`, `fileKey`,
`rootNodeId`, `node` (`lazy` | `expand-all`), `calls`, `nodesFetched`,
`rawBytes`, `build`. `nodesFetched` считает `get_design_context`-ответы из
манифеста (у metadata-only fetch — `0`).

Ошибки (сбой MCP, кривой URL, невалидный task): компактный JSON в **stderr**
(вида `{"ok":false,"error":...,"hint":...,"code":"mcp_error"}`), stdout пустой,
код выхода `2`. После 1-2 сбоев — переходи на bridge.

## 2. Точечный fetch-node (desktop MCP, по существующей задаче)

Догружает JSX только для выбранных нод в уже существующую задачу.

```bash
python3 opencode/skills/figma-boy/scripts/figma_boy.py fetch-node supplier-flow 34481:252504
python3 opencode/skills/figma-boy/scripts/figma_boy.py fetch-node supplier-flow 34481:252504 34481:253999
```

Флаги:

| Аргумент/флаг | Смысл |
|---|---|
| `TASK` | существующая задача (slug или путь); нужен `task.json` с `fileKey`/`rootNodeId` (или `url`, из которого они парсятся) |
| `NODE_ID [NODE_ID ...]` | один или несколько id нод для `get_design_context` |
| `--mcp-url MCP_URL` | endpoint MCP (по умолчанию `FIGMA_MCP_URL` или desktop URL) |
| `--token TOKEN` | bearer-токен (или env `FIGMA_MCP_TOKEN`) |
| `--timeout-ms N` | таймаут запроса, по умолчанию 30000 |
| `--force` | перекачать метаданные и запрошенные ноды |
| `--tmp-root PATH` | папка задач |

Поведение:

- Работает через прямой MCP по уже созданной задаче; `--url` не нужен. Если
  `task.json` нет или в нём нет `fileKey`/`rootNodeId` (и их не из чего
  распарсить по `url`) — компактный JSON в stderr, exit `2`.
- Id нормализуются (`34481:252504` → `34481:252504`); id вида `I...;...`
  проходят как есть.
- В очередь ставятся только запрошенные `get_design_context` плюс
  `get_metadata` корня, если метаданных ещё нет. Sparse-ответы в ленивом режиме
  детей не раскрывают.
- Уже скачанные ноды пропускаются, если нет `--force` (тогда может быть 0
  вызовов MCP, но `build` всё равно выполняется). `--force` перекачивает
  метаданные и запрошенные ноды.
- Явные id не режутся `--max-nodes`.
- После очереди — авто-`build` и та же компактная сводка в stdout, что у
  `fetch` (с `node: "lazy"`). Ошибки — stderr JSON, exit `2`.

## 3. Bridge (OpenCode `tools["figma"]` в `execute`)

Для удалённого Figma MCP, когда OAuth и вызов инструментов делает OpenCode.
Bridge — локальный HTTP-сервер с той же очередью; сам он в Figma не ходит.

### Запуск в фоне

```bash
python3 opencode/skills/figma-boy/scripts/figma_boy.py bridge \
  --url 'https://www.figma.com/design/FILE/Name?node-id=34481-253368' \
  --task supplier-flow --port 3079
```

Запускай не блокируя: через shell с `background: true` либо

```bash
nohup python3 opencode/skills/figma-boy/scripts/figma_boy.py bridge \
  --url '<url>' --task supplier-flow --port 3079 \
  > .tmp/figma/supplier-flow.bridge.log 2>&1 &
```

Дождись строки про слушающий порт (в stdout или логе):

```json
{"ok":true,"listening":"http://127.0.0.1:3079","task":"supplier-flow","taskDir":"...","node":"lazy"}
```

Флаги: `--url`, `--task`, `--port` (3879), `--host` (127.0.0.1),
`--max-nodes` (100, для eager-раскрытия), `--idle-timeout` (900 сек, авто-стоп
при простое; `0` — выключить), `--force`, `--node-id NODE_ID` (повторяемый —
id ноды для `get_design_context`), `--expand-all` (legacy eager-режим),
`--tmp-root`.

Поведение очереди:

- **Ленивый режим (по умолчанию):** только `get_metadata` корня, если
  `raw/metadata.xml` ещё нет (иначе очередь пуста). Без `--force`
  существующие raw-файлы пропускаются, в том числе sparse-ответы не вызывают
  раскрытия.
- **`--node-id`:** можно повторять, каждый id добавляет `get_design_context`
  нужной ноды (плюс `get_metadata`, если метаданных нет). Уже скачанные ноды
  пропускаются, если нет `--force`. Удобно для точечной догрузки: перезапусти
  bridge на той же задаче с новыми `--node-id`.
- **`--force`:** перекачивает метаданные и запрошенные ноды (манифест `nodes`
  сбрасывается и заполняется заново за запуск).
- **`--expand-all`:** legacy: добавляет JSX корня и рекурсивно раскрывает
  sparse-детей до `--max-nodes`. Вместе с `--node-id` ставит JSX корня плюс
  запрошенные ноды и включает legacy-раскрытие.

Ошибки старта/валидации (кривой URL, занятый порт, битый task): компактный
JSON в **stderr** (`{"ok":false,"error":...}`), stdout пустой, код выхода `2`.

`GET /summary` возвращает `ok`, `done`, `pending`, `task`, `taskDir`,
`fileKey`, `rootNodeId`, `node`, `calls`, `nodesFetched`, `rawBytes`, `build`;
`build` заполнен после `done:true` (авто-сборка; у metadata-only —
`nodesFetched: 0`).

### Pump через `execute` (Code Mode)

Вставь блок в `execute`. Он в цикле берёт пачку до 4 вызовов из
`GET /next-batch?limit=4` (ответ: `done`, `pending`, `calls[]` с
`{id, tool, args, saveAs}`; `limit` по умолчанию 4, допускается 1..8),
запускает MCP-вызовы **параллельно** через `Promise.all` по
`tools["figma"][call.tool](call.args)`, отправляет каждый результат в
`POST /ingest` (порядок ingest любой), затем читает `/summary` и при `done`
шлёт `/shutdown`. Тело ответа MCP в чат не печатается — только компактные
`calls` и `summary`.

```js
const base = "http://127.0.0.1:3879";
const calls = [];
while (true) {
  const batch = await (await fetch(base + "/next-batch?limit=4")).json();
  if (batch.done || batch.calls.length === 0) break;
  const results = await Promise.all(
    batch.calls.map(async (call) => {
      call,
      res: await tools["figma"][call.tool](call.args),
    })
  );
  for (const { call, res } of results) {
    const saved = await (await fetch(base + "/ingest", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: call.id, tool: call.tool, result: res }),
    })).json();
    calls.push({ tool: call.tool, saved: saved.saved, bytes: saved.bytes, pending: saved.pending });
  }
}
const summary = await (await fetch(base + "/summary")).json();
if (summary.done) {
  await fetch(base + "/shutdown", { method: "POST" });
}
({ calls, summary });
```

Сниппет сам проходит все раунды: пустая очередь (`done: true`, `calls: []`)
сразу завершает цикл, а если в очереди больше 4 вызовов — следующие раунды
добирают остаток. За один раунд `execute` до 4 целевых MCP-вызовов идут
параллельно (вместо последовательных раундов ожидания), поэтому партия
`get_design_context` заметно быстрее; тела ответов по-прежнему остаются в
файлах. `GET /next` (одиночный вызов) сохранён для простых сценариев. Если
`summary.ok` false — смотри `summary.build.error`.

### Рабочий цикл через OpenCode MCP

1. Подними bridge **без** `--node-id` — он ленивый, очередь = только метаданные
   корня. Прогони pump-блок до `summary.done` (сниппет сам шлёт `/shutdown`).
2. Изучи метаданные дешёвыми командами, найди кандидатов:

```bash
python3 opencode/skills/figma-boy/scripts/figma_boy.py outline supplier-flow
python3 opencode/skills/figma-boy/scripts/figma_boy.py find supplier-flow 'modal|banner' --regex
```

`find` на metadata-only ищет по именам/структуре, а не по видимым текстам:
по заголовку или тексту он вернёт `(no matches)` + hint догрузить JSX
кандидатов.

3. Перезапусти bridge на той же задаче и порту с выбранными нодами (флаг
   повторяемый). Метаданные уже есть — они пропустятся, скачается только
   запрошенный JSX:

```bash
python3 opencode/skills/figma-boy/scripts/figma_boy.py bridge \
  --url '<url>' --task supplier-flow --port 3079 \
  --node-id 34481:252504 --node-id 34481:253999
```

4. Прогони pump-блок до `summary.done` (авто-`build`).
5. Читай `slice`/`text` по выбранным нодам. Нужны ещё ноды — повтори шаги 3–4
   с новыми `--node-id` (уже скачанные пропустятся; перекачать — `--force`).

## Ветка: несколько кандидатов с одинаковым именем компонента

Если `find` по имени компонента (например, `banner`/`alert`/`notification`/
`button` или однотипные модалки) вернул несколько инстансов, не угадывай и не
различай их скриншотами — опознавай по дешёвым header/title-нодам:

1. Возьми id найденных инстансов; из id вида `I<ancestorId>;...` вытащи
   `<ancestorId>` — это id предка-контейнера (часто сама модалка/секция).
   Собери уникальные id предков-контейнеров.
2. Посмотри в метаданных детей каждого предка (`outline TASK <ancestor-id>`) и
   найди мелкую header/title-ноду — например, `Build/Drawer_Header` или
   header/title-фрейм.
3. Скачай JSX **сначала только этих шапок**, а не целых кандидатов, одной
   пачкой: для desktop MCP —
   `fetch-node supplier-flow <h1> <h2> <h3> <h4>`, для OpenCode MCP — один
   bridge на той же задаче с повторяемым
   `--node-id <h1> --node-id <h2> --node-id <h3> --node-id <h4>` и
   параллельным pump-блоком (до 4 вызовов за раунд).
4. Прогони pump-блок до `summary.done` (авто-`build`).
5. Опознай нужный контейнер через `text TASK <header-id>` (видимый
   заголовок/тексты) или `find TASK '<visible-title>'`. В метаданных видимых
   заголовков нет — они появляются только после скачивания JSX шапки.
6. Только после опознания нужного контейнера добери целевой лист
   (`banner`/кнопку/и т.п.), если он ещё не скачан: ровно его
   `fetch-node TASK <leaf-id>` или повторным bridge с `--node-id <leaf-id>`.

**Анти-паттерн:** не вызывай `get_screenshot` по кандидатам, чтобы опознать
заголовок или видимый текст — это медленно и для извлечения разметки не нужно
(скриншоты только для настоящих визуальных вопросов, и не пакетом по всем
кандидатам). Не качай целиком модалки/соседние/несвязанные ноды ради опознания
заголовка и не включай `--expand-all`: для этого достаточно пачки мелких
header-нод + `text`/`find`.

## Траблшутинг

- **Порт занят** — stderr JSON `{"ok":false,"error":"cannot bind ..."}`, exit 2; возьми другой `--port`.
- **Логи сервера** — в файле, куда перенаправил stderr/stdout
  (например `.tmp/figma/<task>.bridge.log`); запросы в лог не пишутся.
- **Desktop MCP недоступен** — проверь Figma desktop / Dev Mode / MCP server и
  `--mcp-url`; либо переходи на bridge.
- **Удалённый MCP** — токен через `--token` или `FIGMA_MCP_TOKEN`, endpoint
  через `--mcp-url` или `FIGMA_MCP_URL`.
- **`slice`/`text` пишет `meta-only` и hint** — это норма для ленивой выкачки:
  скачай ровно эту ноду (`fetch-node TASK <id>` или
  `bridge --task TASK --node-id <id>`), затем повтори срез. `--expand-all` —
  только если действительно нужно всё дерево (дорого).
- **`find` вернул `(no matches)` на metadata-only** — искали видимый текст, а
  индексированы только имена; в выводе будет hint
  (`figma-boy fetch-node TASK <id> | figma-boy bridge --task TASK --node-id <id>`).
  Скачай JSX кандидатов и повтори `find`/`text`; скриншоты для этого не нужны.
- **Задача уже существует / resume** — существующие `raw/metadata.xml` и
  запрошенные `get_design_context` пропускаются; догрузка новых нод — повторный
  запуск с `--node-id` или `fetch-node` без `--force`. Перекачать — `--force`
  (метаданные и запрошенные ноды). В ленивом режиме старые sparse-файлы не
  раскрывают детей.
- **`fetch-node` не находит задачу** — сначала создай её `fetch`/`bridge`;
  команда требует существующий `task.json`.
- **Не запускай bridge и direct fetch одновременно** на одной задаче — они
  пишут в один `task.json` и `raw/`.
- Bridge сам остановится по `--idle-timeout`; вручную — `POST /shutdown`.

