---
name: figma-boy
description: >-
  Figma через MCP с выкачкой в .tmp/figma/<task>/ и Python-CLI для дешёвых срезов документа
  (outline/find/slice) без засорения контекста.
  USE WHEN: ссылка на figma.com, design-to-code, «посмотри макет», «выкачай Figma», навигация по шагам/модалкам.
  NOT FOR: общий код-стайл (bg-dev), правила visual QA и расхождений с макетом (bg-figma).
disable-model-invocation: false
---

# figma-boy — Figma в файлы, точечные срезы в чат

Скачивает ответы Figma MCP в `<repo>/.tmp/figma/<task>/` и даёт CLI для маленьких
срезов (`outline` / `find` / `slice`). Raw-ответы в контекст не попадают.

По умолчанию выкачка **ленивая**: сначала только `get_metadata` корня и
metadata-only сборка, а JSX качается точечно для выбранных нод.

## Всегда

- **Не** вызывай `get_design_context` напрямую в чате на больших нодах. Только
  выкачка в файлы: `figma-boy fetch` / `figma-boy fetch-node` или `figma-boy bridge` → затем CLI.
- **Не** читай `raw/*` (и `build/document.json`) глазами. Только
  `outline` → `find` → `slice` / `text`.
- **Метаданные — это имена/структура/геометрия, не видимые тексты.** Не ищи
  заголовок или текст через `get_screenshot`; для видимого текста скачивай JSX
  кандидатов и используй `text`/`find`. Скриншоты — только для настоящих
  визуальных вопросов, не для опознания модалки/заголовка.
- **Ленивый цикл по умолчанию**: `fetch`/`bridge` берут только метаданные корня;
  JSX нужных нод добирай через `fetch-node` (desktop MCP) или `bridge --node-id`
  (OpenCode MCP, флаг повторяемый). `--expand-all` — legacy-запас для случаев,
  когда реально нужно всё дерево: он дорогой по времени и числу вызовов.
- После 1-2 сбоев MCP — стоп, сообщи ошибку и предложи bridge. Не долби.
- Задача лежит в `.tmp/figma/<task>/`; `build` запускается автоматически после
  fetch / fetch-node / bridge. Metadata-only сборка (`source: "meta"`,
  `hasJsx: false`) — нормальный результат, а не ошибка.
- Вывод CLI — единственный источник правды; тела MCP-ответов не печатай.

## Скрипт

Путь зависит от того, где установлен скилл:

```bash
# скилл в репо
FIGMA_BOY="python3 opencode/skills/figma-boy/scripts/figma_boy.py"
# или глобально
FIGMA_BOY="python3 ~/.config/opencode/skills/figma-boy/scripts/figma_boy.py"
```

В примерах ниже `$FIGMA_BOY ...`. Все команды принимают `--tmp-root PATH`
(после команды); по умолчанию `<repo>/.tmp/figma` или `FIGMA_BOY_TMP_ROOT`.

## Быстрый старт

1. Выбери slug задачи, например `supplier-flow`.
2. Выкачай корень лениво — только метаданные (подробности — `references/fetch.md`):

```bash
$FIGMA_BOY fetch --url 'https://www.figma.com/design/FILE/Name?node-id=34481-253368' \
  --task supplier-flow
```

Если прямой MCP недоступен (или Figma через удалённый `tools["figma"]` в
`execute`) — поднимай bridge и прокачай очередь: см. `references/fetch.md`.

3. Навигируйся по метаданным — они уже собраны в `document.json`. `outline` и
   `find` на metadata-only работают по **именам и структуре**: видимых текстов
   там нет, пока не скачан JSX, поэтому `find` по видимому тексту вернёт
   `(no matches)` и hint:

```bash
$FIGMA_BOY outline supplier-flow
$FIGMA_BOY find supplier-flow 'модалка|banner' --regex
$FIGMA_BOY outline supplier-flow <candidate-id>
```

Модалки в Figma часто лежат **соседними** top-level инстансами, а не детьми
шага — ищи их через `outline` корня и `find`. У instance-нод id вида
`I<ancestorId>;...`: префикс после `I` до `;` — id инстанса-предка, по нему
ищи кандидата-модалку/анцестора в `outline`/`find`.

4. Скачай JSX только выбранных нод:

```bash
# desktop MCP напрямую, один или несколько id
$FIGMA_BOY fetch-node supplier-flow <candidate-id>
$FIGMA_BOY fetch-node supplier-flow <candidate-id> <component-id>
```

Для OpenCode MCP перезапусти/продолжи bridge на той же задаче с повторяемым
`--node-id` и прокачай очередь (`references/fetch.md`).

5. Читай срезы и тексты:

```bash
$FIGMA_BOY slice supplier-flow <candidate-id> --depth 1
$FIGMA_BOY slice supplier-flow <leaf-id> --full
$FIGMA_BOY text supplier-flow <container-id>
```

Если `slice`/`text` попали на meta-only ноду, вывод печатает подсказку
(`hint: fetch JSX: figma-boy fetch-node ... | figma-boy bridge --task ... --node-id ...`)
— выполни её для нужной ноды и повтори срез. Добирай новые ноды только по мере
необходимости.

Типичная лестница: страница → шаг → модалка → футер → кнопка.
`--expand-all` (у `fetch` и `bridge`) — только legacy-фолбэк, когда действительно
нужно всё поддерево: он качает JSX корня и рекурсивно sparse-детей до
`--max-nodes`, это много последовательных вызовов.

## Как найти нужную ноду/модалку

- `outline`/`find` по метаданным индексируют имена слоёв/компонентов,
  структуру и геометрию; видимых текстов и заголовков там нет. `find` по
  видимому тексту на metadata-only печатает `(no matches)` и hint с командами
  догрузки JSX.
- Если `find` по имени компонента (например, `banner`/`alert`/`notification`/
  `button` или однотипные модалки) вернул несколько кандидатов, не различай их
  скриншотами. Возьми id инстансов из `outline`/`find`; из id вида
  `I<ancestorId>;...` выведи уникальные id предков-контейнеров.
- Затем посмотри в метаданных детей каждого предка (`outline TASK <ancestor-id>`)
  и найди там **мелкую header/title-ноду** (например, `Build/Drawer_Header` или
  header/title-фрейм). Скачай JSX **сначала только этих шапок** одной пачкой —
  `fetch-node TASK <h1> <h2> ...` или один запуск bridge с повторяемым
  `--node-id` (параллельный pump берёт до 4 вызовов за раунд) — и опознай
  нужный контейнер через `text TASK <header-id>` / `find` по видимому
  заголовку. Видимый заголовок появляется только после скачивания JSX.
- **Не используй `get_screenshot`/скриншоты для опознания заголовков и текстов.**
  Это медленно и не нужно для извлечения разметки; скриншоты — только для
  настоящих визуальных вопросов и никогда не для пакетной съёмки всех
  кандидатов.
- Только после опознания нужного контейнера добирай целевой лист
  (`banner`/кнопку/и т.п.), если он ещё не скачан: точечно через `fetch-node`
  или bridge `--node-id`. Не качай целиком модалки/соседние/несвязанные ноды
  ради опознания заголовка и не включай `--expand-all`.

## Карта документации

| Что нужно | Файл |
|---|---|
| Выкачка: `fetch`, `fetch-node`, `bridge` + pump в `execute`, `--expand-all` | `references/fetch.md` |
| Команды, форматы вывода, slice/depth, id, раскладка, траблшутинг | `references/cli.md` |

## Стоп-правила

- MCP не отвечает 1-2 раза → стоп, отчёт, рекомендация bridge.
- Огромный вывод `slice` → уменьшай `--depth` (0 или 1), не читай raw.
- Не нашёл ноду → `outline` родителя / `find`; не угадывай id.
- `slice`/`text` печатает meta-only и hint → это не ошибка: скачай ровно эту
  ноду через `fetch-node` или `bridge --node-id`, не включай `--expand-all`.

