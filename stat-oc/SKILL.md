---
name: stat-oc
description: >-
  Finds where an OpenCode project wastes money and time by reading opencode.db:
  fat context, expensive steps, reasoning spend, slow commands, sleep-polling,
  failed/duplicate/aborted calls. Prints a ranked list of problems with a fix.
  USE WHEN: «куда уходят токены», «почему проект дорогой», «разбери этот чат»,
  «что чинить в AGENTS.md», audit of agent flow or a single session.
  NOT FOR: reading logs, editing code, pricing research, other assistants.
disable-model-invocation: true
---

# stat-oc

A debug tool, not an archive. It reads the OpenCode database, finds the biggest
waste, prints problems in plain language with one concrete fix each, and exits.

**It never writes files.** The database is the source; a saved report would go
stale and would not answer "did it get better after the fix".

## Run it

`<skill>` is this skill's directory.

```sh
python3 <skill>/scripts/stat_oc.py                    # current project, all time
python3 <skill>/scripts/stat_oc.py --since 14d        # current project, last 14 days
python3 <skill>/scripts/stat_oc.py --session <id>     # one chat (id prefix is enough)
python3 <skill>/scripts/stat_oc.py --agent build
python3 <skill>/scripts/stat_oc.py --model deepseek/deepseek-v4.1-flash-1017
python3 <skill>/scripts/stat_oc.py --all              # every project
python3 <skill>/scripts/stat_oc.py --list-projects    # what can be analyzed
```

Useful flags: `--top N` (default 5), `--all-findings`, `--minute-rate 0.25`
($ per minute, only to rank time against money), `--json`.

## What the agent does

1. Pick the scope from what the user asked; when unsure, use the project of the
   current directory and say which path you analyzed.
2. Run the script. Show its output **as is**.
3. Never invent or recompute numbers: every figure is in the script output.
   You may add at most a short paragraph tying one finding to the user's question.
4. Do not save the report. If the user asks for a file, run with `--json` or copy
   the text — but do not make it a habit.

If the script reports unsupported schema or a missing table, say so and stop.
Do not guess columns.

## Scope

| flag | meaning |
| --- | --- |
| none | project that contains the current directory |
| `--project PATH` | project that contains PATH |
| `--session ID` | one chat (prefix works) |
| `--all` | every project in the database |
| `--since 7d` | sessions active since: `24h`, `7d`, `2w`, or a date |
| `--agent` / `--model` | filter sessions after loading |

One "chat" in the report is a root session plus its subagent children.

## Output

```
# <project>

87 чатов · 8463 шагов · $455 · контекст медиана 98k (пик 223k) · компакций 39

## Проблемы

1. **[деньги] Контекст упирается в потолок.** Медиана 98k, пик 223k, компакций 39.
   Токены выше 50k стоили ≈$175. ...
   → Держать контекст ниже 50k: новый чат, делить задачу, grep вместо cat ...

_Показаны 5 из 8. Эти 5 — ≈97% найденных потерь. Ещё 3: ... Полный список — `--all-findings`._
```

The footer is deliberate: five problems are the Pareto set. If the user wants
the tail, `--all-findings`.

Areas: `деньги`, `время`, `качество`.

## Rules (all computed, never guessed)

| key | fires when | measures |
| --- | --- | --- |
| `context` | prompt above 50k or compactions | cost of excess context + static prefix + tool-output share |
| `step_outlier` | one chat far above project p90 | money on excess steps |
| `reasoning_share` | reasoning ≥40% of generated | output-priced thinking |
| `cache_miss` | cache hit <80% | full-price input |
| `sleep_polling` | ≥3 `sleep N` calls | minutes spent sleeping |
| `long_tools` | calls over 60s | extra minutes (capped per call) |
| `aborted` | ≥3 aborted steps | $ and minutes |
| `provider_errors` | ≥3 provider errors | minutes and error types |
| `failing_tool` | one tool fails ≥10% | extra steps |
| `duplicates` | same call repeated | minutes |

Impact = `money + minutes × minute_rate`; that is only a ranking key.

## Caveats

- **Schema drift.** All SQL lives in `scripts/statoc/db.py`. Missing optional
  tables (parts, instruction state) degrade the report; missing required tables
  stop it with a clear message.
- **Prices** are fitted from the project's own `cost` rows. With fewer than ~30
  priced calls the script falls back to defaults, so money estimates are rough.
- **Estimates are upper bounds**, not invoices. A long chat may be long for a
  reason; the finding is a prompt to look, not a verdict.
- **One repo can have several project ids** (OpenCode hashes changed between
  versions). The resolver takes all ids of the deepest matching worktree.
- Slow commands interrupted by the user are capped when summing the waste, so
  one hung command cannot dominate the totals.
