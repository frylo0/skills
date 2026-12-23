# CLI figma-boy: команды и форматы

Вход: `python3 <skill>/scripts/figma_boy.py [COMMAND] ...`.
Все команды принимают `--tmp-root PATH` (ставь после команды) — папка задач;
иначе `FIGMA_BOY_TMP_ROOT`, иначе `<repo>/.tmp/figma`, где `repo` — ближайший
предок cwd с `.git` (override: `FIGMA_BOY_REPO_ROOT`).

`TASK` — slug `[A-Za-z0-9._-]+` (резолвится в `<tmp_root>/<slug>`) либо путь с
`/` или существующая папка (используется как есть).

Раскладка задачи:

```
<task>/task.json
<task>/raw/metadata.xml
<task>/raw/<safeNodeId>.get_design_context.txt
<task>/build/document.json
<task>/build/classes.json
```

## Команды

| Команда | Назначение |
|---|---|
| `build TASK [--force]` | собрать индекс из `raw/`; `--force` пересобрать |
| `outline TASK [NODE_ID]` | дети ноды (по умолчанию — корень) |
| `find TASK QUERY [--limit N] [--regex]` | поиск по именам и текстам |
| `slice TASK NODE_ID [--depth N] [--full] [--compact] [--no-defs]` | JSX-срез ноды |
| `text TASK NODE_ID` | видимые тексты под нодой |
| `stats TASK` | статистика сборки/raw (JSON) |
| `list` | список задач в tmp-root |
| `fetch ...` | выкачка URL напрямую; по умолчанию лениво — только метаданные корня (`--expand-all` — legacy bulk) |
| `fetch-node TASK NODE_ID [NODE_ID ...]` | догрузить JSX выбранных нод в существующую задачу (direct MCP) |
| `bridge ...` | HTTP-bridge `tools.figma`; по умолчанию лениво, `--node-id` (повторяемый) — точечные ноды, `--expand-all` — legacy bulk |

Подробности и флаги выкачки — `references/fetch.md`.

## Модель дерева и id

Индекс строится из `raw/metadata.xml` (скелет) и JSX-ответов
`get_design_context`. У ноды есть `kind`, `name`, `bytes`, `childCount`,
`hasJsx`, `hidden`, `source`.

- Реальные id — из `data-node-id` Figma: `34481:253368` (принимаются и в форме
  `34481-253368`), встречаются `I...`. У instance-нод id вида
  `I<ancestorId>;...`: префикс после `I` до `;` — id инстанса-предка, полезный
  ориентир для поиска кандидата-модалки/анцестора.
- Синтетические id начинаются с `~` (`~<root>#<n>`): элементы без id, в том
  числе meta-only.
- `no-jsx` в выводе `outline` — у ноды нет JSX-спана (`hasJsx:false`,
  meta-only); `slice` для неё печатает заголовок, hint и детей, а не JSX.
- `hidden` — нода скрыта в макете.
- Metadata-only сборка валидна: `source: "meta"`, `hasJsx: false`; `outline` и
  `find` работают по именам и структуре из метаданных. Видимых текстов в
  метаданных нет — они появляются в индексе `find`/`text` только после
  скачивания JSX.

## Форматы вывода

### `outline TASK [NODE_ID]`

```
# outline 34481:252504 frame "Desktop/Поставщик" — 18 children
34481:252505 | frame | 12.3KB | 4 | Шапка
34481:252510 | instance | 2.1KB | 0 | ◆ RITM-Button/Grayscale/MD
~34481:252504#3 | element | 0B | 0 | | no-jsx
```

Строка ребёнка: `id | kind | bytes | kids | name[ | hidden,no-jsx]`.
Нет детей — `(no children)`.

### `find TASK QUERY [--limit 30] [--regex]`

Поиск без учёта регистра по именам (`name`) и текстам (`text`).
С `--regex` — регулярное выражение Python (тоже без учёта регистра).
Работает и на metadata-only сборке (по именам из метаданных).

```
34481:253999 | name | instance | ◆ RITM-Button/Grayscale/MD
~34481:248709#178 | text | p | Отменить заявку
... (12 more)
```

Строка: `id | type | kind-or-tag | snippet`. Третье поле: для `name` — kind
(или tag) ноды; для `text` — имя ноды, иначе kind/tag. `snippet` до 120
символов. Лишние — `... (N more)`.

Нет совпадений — `(no matches)`. На metadata-only документе (в нём нет JSX,
`jsxElements == 0`) индексированы только имена, поэтому вдобавок печатается
hint (пример для задачи `supplier-flow`):

```
(no matches)
hint: metadata-only indexes names, not visible texts; fetch candidate node(s) for visible text/nodal title: figma-boy fetch-node supplier-flow <id> | figma-boy bridge --task supplier-flow --node-id <id> (rebuilds automatically)
```

В документе с JSX (или mixed) при отсутствии совпадений печатается только
`(no matches)` без hint.

## `text TASK NODE_ID`

Тексты под нодой в DOM-порядке, по строке; подряд идущие дубли
склопываются. Скрытые JSX-ноды **не фильтруются**: извлекаются все `p`/тексты
под запрошенной нодой (флаг `hidden` виден в `outline` и meta-only выводе
`slice`). Нет текста — `(no text)`.

Для meta-only ноды печатает сохранённый `text`, а если его нет — строку
`(meta-only node <id>: ...; no JSX text)` и следующей строкой hint:

```
hint: fetch JSX: figma-boy fetch-node supplier-flow 34481:253999 | figma-boy bridge --task supplier-flow --node-id 34481:253999
```

Hint подсказывает обе команды точечной прогрузки этой ноды: direct `fetch-node`
или bridge с `--node-id`. После прогрузки и auto-`build` повтори `text`.

## `stats TASK`

Одна строка JSON:

```json
{"task":"supplier-flow","taskDir":"/.../.tmp/figma/supplier-flow","rootId":"34481:253368","rawFiles":{"count":22,"bytes":1689144},"nodes":{"total":4000,"bySource":{"both":120,"jsx":300,"meta":3580}},"search":1000,"classes":42,"documentBytes":3000000}
```

Ключи: `task`, `taskDir`, `rootId`, `rawFiles{count,bytes}`,
`nodes{total,bySource}`, `search`, `classes`, `documentBytes`.

`rawFiles` считает только `*.get_design_context.txt` (JSX и sparse);
`raw/metadata.xml` не входит ни в `count`, ни в `bytes` (metadata-only задача
покажет `count: 0`).

## `list`

```
supplier-flow | 34481:253368 | 22 | 1.5MB | yes
```

Поля: `name | rootId | fetched | rawBytes | built` (`yes`/`no`). `fetched` и
`rawBytes` считают `get_design_context`-ответы (без `metadata.xml`). Пусто —
`(no tasks)`.

## `build TASK [--force]`

Пишет `build/document.json` и `build/classes.json`, в stdout — компактный JSON
с `ok`, `taskDir`, `rootId`, `stats`, `document`, `documentBytes`, `classes`,
`classesBytes`.

## Slice: как читать JSX-срез

- По умолчанию `--depth 1`: выбранная нода рендерится целиком, прямые дети —
  оболочками (их дети свёрнуты), глубже — ref-комментарии.
- `--depth 0`: открывающий тег выбранной ноды + ref-комментарии на прямых
  детях + закрывающий тег.
- `--depth N`: N уровней ниже выбранной ноды; глубже — ref-комментарии.
- `--full`: всё поддерево выбранной ноды целиком, без свёрток.
- Листья и мелкие элементы рендерятся точным исходным разметочным куском
  (`className` и т.п. сохраняются).
- `--compact`: убрать отступы/переносы, насколько безопасно.
- `--no-defs`: не подключать defs.

Ref-комментарий в срезе:

```
{/* figma-boy-ref 34481:252510 "◆ RITM-Button/Grayscale/MD" div kids=2 bytes=2.1KB — figma-boy slice 34481:252510 */}
```

Это значит: сюда свёрнута нода с таким id; раскрыть —
`figma-boy slice TASK 34481:252510`.

### Defs перед разметкой

Если в срезе используются `img`-переменные, в начало добавляется
`const assetPathPrefix = ...` и нужные `const imgX = ...`. Если используются
кастомные теги-хелперы (например `Point`), добавляются их функции/типы. Блоки
отделены пустой строкой от разметки; отключаются `--no-defs`.

### Meta-only нода

У ноды нет JSX-спана: `slice` печатает заголовок `# slice <id> ...`, строку

```
meta-only: no JSX; source=meta bytes=0B kids=3 hidden=false meta=(x=160, y=100, width=1440, height=948)
```

следом hint для точечной догрузки именно этой ноды:

```
hint: fetch JSX: figma-boy fetch-node supplier-flow 34481:253999 | figma-boy bridge --task supplier-flow --node-id 34481:253999
```

и список детей. Это не ошибка, код выхода `0`: либо дальше раскрывай детей
через `outline`/`slice`, либо выполни hint (direct `fetch-node` или bridge с
`--node-id`), затем повтори `slice`. `--expand-all` для этого не нужен.

## Типичная лестница

Ленивый цикл: метаданные → навигация → точечный JSX → срез.

```bash
FIGMA_BOY="python3 opencode/skills/figma-boy/scripts/figma_boy.py"

$FIGMA_BOY fetch --url '<figma-url>' --task supplier-flow            # только метаданные + auto-build
$FIGMA_BOY outline supplier-flow                                     # верхний уровень
$FIGMA_BOY find supplier-flow 'модалка|banner|alert|button' --regex   # компоненты по имени из метаданных
$FIGMA_BOY outline supplier-flow <ancestor-id>                       # дети кандидата: найти header/title-ноду
$FIGMA_BOY fetch-node supplier-flow <h1> <h2> <h3>                   # батч мелких header-нод (или bridge --node-id; pump по 4 параллельно)
$FIGMA_BOY text supplier-flow <h1>                                   # опознать контейнер по видимому заголовку
$FIGMA_BOY slice supplier-flow <container> --depth 1                 # структура нужного контейнера
$FIGMA_BOY fetch-node supplier-flow <leaf>                           # точечно целевой лист (banner/button/...), если ещё не скачан
$FIGMA_BOY slice supplier-flow <leaf> --full                         # точная разметка листа
$FIGMA_BOY text supplier-flow <container>                            # все тексты разом
```

Metadata-only `build` после первого шага — ожидаемый результат, а не ошибка:
`outline`/`find` уже работают (по именам, без видимых текстов), а JSX качается
только для нужных нод. При OpenCode MCP вместо `fetch-node` перезапусти bridge
с повторяемым `--node-id` и прокачай очередь (см. `references/fetch.md`);
параллельный pump-блок берёт до 4 вызовов за раунд.

Модалки в Figma часто — соседние top-level инстансы, а не дети шага: проверяй
`outline supplier-flow` корня и `find`. Если `find` вернул несколько
однотипных инстансов (одинаковое имя компонента), возьми из их id вида
`I<ancestorId>;...` уникальные id предков-контейнеров, найди в метаданных
детей каждого предка мелкую header/title-ноду (например, `Build/Drawer_Header`
или header/title-фрейм), скачай JSX только этих шапок одной пачкой и опознай
нужный контейнер через `text`/`find` по заголовку. Целевой лист (`banner`/
кнопку/и т.п.) добирай лишь после опознания контейнера и только если его ещё
нет. Скриншоты для опознания заголовка/текста не нужны — только для настоящих
визуальных вопросов.

## Траблшутинг

- `task directory not found` — сначала выкачай макет (`figma-boy fetch`/`bridge`).
- `document not built` — выполни `figma-boy build TASK` (обычно уже после fetch).
- `node not found` — возьми id из `outline` родителя или `find`; проверь
  форму id (`34481:253368` или `34481-253368`).
- Срез слишком большой — `--depth 0` или `--depth 1`, затем `--compact`;
  смотри `stats` и иди к конкретной ноде.
- Meta-only нода в `slice`/`text` с hint — норма; скачай эту ноду через
  `fetch-node`/`bridge --node-id`, не включай `--expand-all`.
- `find` → `(no matches)` + hint на metadata-only — искали видимый текст;
  скачай JSX кандидатов (`fetch-node`/`bridge --node-id`) и повтори `find`/`text`.
  Скриншоты для опознания заголовка не нужны.
- `fetch-node`: `task manifest not found` — задачи ещё нет, сначала
  `fetch`/`bridge`; иначе ошибки в stderr JSON, exit `2`.

