"""Rules that turn metrics into human-readable problems with a suggested fix.

Every number in a finding is computed here, from the database. The model that
runs this skill may reword the findings but must not invent numbers.
"""
from __future__ import annotations

from dataclasses import dataclass

from .metrics import CEILING_TOKENS, Scope

MINUTE_RATE_DEFAULT = 0.25  # $ per minute, used only to rank money vs time

STATIC_LABELS = {
    "core/skill-guidance": "скиллс-индекс",
    "core/codemode": "каталог инструментов",
    "core/instructions": "AGENTS.md",
    "core/mcp-guidance": "MCP-инструкции",
    "core/environment": "env",
    "core/date": "дата",
    "core/agent": "промпт агента",
}

TOOL_FIXES = {
    "edit": "правило «сначала прочитать файл, потом править» — edit падает на устаревшем тексте",
    "write": "правило «не перезаписывать чужую правку» — проверить путь и содержимое",
    "read": "проверять путь: read не умеет читать каталог",
    "grep": "проверять regex: шаблон не компилируется",
    "glob": "проверять шаблон и стартовый каталог",
    "shell": "проверять команду и cwd до запуска",
    "execute": "проверять код до запуска",
    "websearch": "инструмент не работает в этой сети — убрать из агента или заменить",
    "webfetch": "инструмент не работает в этой сети — убрать из агента или заменить",
    "skill": "скилл не загружается — проверить id и путь",
}


def usd(x: float) -> str:
    return f"${x:.2f}" if x < 10 else f"${x:,.0f}"


def k(x: int) -> str:
    if x >= 1_000_000:
        return f"{x / 1e6:.1f}M"
    if x >= 10_000:
        return f"{x / 1000:.0f}k"
    return str(int(x))


def pct(x: float) -> str:
    value = x * 100
    if value < 1:
        return f"{value:.1f}%"
    return f"{value:.0f}%"


def plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def steps_word(n: int) -> str:
    return f"{n} {plural(n, 'шаг', 'шага', 'шагов')}"


def times_word(n: int) -> str:
    return f"{n} {plural(n, 'раз', 'раза', 'раз')}"


def call_word(n: int) -> str:
    return f"{n} {plural(n, 'вызов', 'вызова', 'вызовов')}"


def hour_word(n: int) -> str:
    return f"{n} {plural(n, 'час', 'часа', 'часов')}"


@dataclass
class Finding:
    key: str
    area: str  # money | time | quality
    title: str
    evidence: str
    fix: str
    money: float = 0.0
    minutes: float = 0.0

    def impact(self, minute_rate: float) -> float:
        return self.money + self.minutes * minute_rate


def _context(scope: Scope) -> Finding | None:
    """One finding for all context money: fat prompts, static prefix, tool filler."""
    excess_tokens = 0
    context_money = 0.0
    static_money = 0.0
    for m in scope.metrics:
        price = scope.price(m.model, "cache_read")
        for prompt in m.prompts:
            excess = max(0, prompt - CEILING_TOKENS - m.static_tokens)
            excess_tokens += excess
            context_money += excess * price
        static_money += m.static_tokens * m.steps * price

    if (
        context_money < max(1.0, 0.03 * scope.cost)
        and scope.compactions < 2
        and excess_tokens < 1_000_000
    ):
        return None

    filler_share = (
        scope.tool_out_tokens / scope.positive_delta if scope.positive_delta else 0.0
    )
    top_tool = scope.tool_out_by_name.most_common(1)
    filler = ""
    if filler_share >= 0.25 and top_tool:
        filler = (
            f" Вывод инструментов — {pct(filler_share)} роста контекста "
            f"(больше всего {top_tool[0][0]} {k(top_tool[0][1])})."
        )
    static = ""
    if scope.steps:
        per_step = scope.static_total // scope.steps
        if static_money > 0:
            static = (
                f" Статический префикс ≈{k(per_step)} токенов на каждый шаг "
                f"≈{usd(static_money)}."
            )
        else:
            static = f" Статический префикс ≈{k(per_step)} токенов на каждый шаг."

    if context_money > 0:
        above = f"Токены выше {k(CEILING_TOKENS)} стоили ≈{usd(context_money)}."
    else:
        above = (
            f"Токены выше {k(CEILING_TOKENS)}: {k(excess_tokens)} "
            "(цена модели не видна — бесплатная)."
        )

    return Finding(
        key="context",
        area="money" if context_money > 0 else "quality",
        title="Контекст упирается в потолок",
        evidence=(
            f"Медиана {k(scope.median_prompt)}, пик {k(scope.peak_prompt)}, "
            f"компакций {scope.compactions}. {above}{filler}{static}"
        ),
        fix=(
            f"Держать контекст ниже {k(CEILING_TOKENS)}: новый чат на новую тему, "
            "делить задачу, `grep`/`head`/`codegraph` вместо `cat`, "
            "выключить неиспользуемые скиллы и MCP."
        ),
        money=context_money,
    )


def _step_outlier(scope: Scope) -> Finding | None:
    """Flag the single fattest chat, measured against the project's own p90."""
    if len(scope.roots) < 3:
        return None
    ordered = sorted(r.steps for r in scope.roots)
    median = ordered[len(ordered) // 2]
    p90 = ordered[int(len(ordered) * 0.9)]
    baseline = max(p90, 3 * median)
    worst = max(scope.roots, key=lambda r: r.steps)
    if worst.steps <= baseline * 1.5:
        return None
    extra = worst.steps - baseline
    money = extra * (worst.cost / worst.steps if worst.steps else 0.0)
    if money < 2.0:
        return None
    return Finding(
        key="step_outlier",
        area="money",
        title="Один чат съедает бюджет проекта",
        evidence=(
            f"«{worst.title}» — {steps_word(worst.steps)}, {usd(worst.cost)} "
            f"({pct(worst.cost / max(scope.cost, 1e-9))} бюджета) при обычных {baseline} шагах. "
            f"Лишние {steps_word(extra)} ≈{usd(money)}."
        ),
        fix="Резать такие задачи на 3–4 подзадачи; начинать с плана, а не с правок.",
        money=money,
    )


def _reasoning_share(scope: Scope) -> Finding | None:
    if not scope.out + scope.reasoning:
        return None
    share = scope.reasoning / (scope.out + scope.reasoning)
    money = sum(m.reasoning * scope.price(m.model, "output") for m in scope.metrics)
    if share < 0.4:
        return None
    if money <= 0 and scope.reasoning < 20_000:
        return None
    if money > 0 and money < max(1.0, 0.05 * scope.cost):
        return None
    if money > 0:
        evidence = (
            f"reasoning {k(scope.reasoning)} токенов = {pct(share)} сгенерированного, "
            f"по цене выхода это {usd(money)}."
        )
    else:
        evidence = (
            f"reasoning {k(scope.reasoning)} токенов = {pct(share)} сгенерированного; "
            "цена модели не видна."
        )
    return Finding(
        key="reasoning_share",
        area="money" if money > 0 else "quality",
        title="Дорогое мышление",
        evidence=evidence,
        fix="Для механических правок брать variant low: reasoning оплачивается как output.",
        money=money,
    )


def _cache_miss(scope: Scope) -> Finding | None:
    total = scope.cache_read + scope.fresh_in
    if not total:
        return None
    hit = scope.cache_read / total
    if hit >= 0.8 or scope.fresh_in < 100_000:
        return None
    money = 0.0
    for m in scope.metrics:
        money += m.fresh_in * max(
            0.0, scope.price(m.model, "input") - scope.price(m.model, "cache_read")
        )
    if money <= 0:
        return None
    return Finding(
        key="cache_miss",
        area="money",
        title="Кэш промахивается",
        evidence=f"Попадание в кэш {pct(hit)}, свежий ввод {k(scope.fresh_in)} — переплата ≈{usd(money)}.",
        fix="Не менять префикс (AGENTS.md, скиллы) посреди задачи — это сбрасывает кэш.",
        money=money,
    )


def _sleep_polling(scope: Scope) -> Finding | None:
    calls = sum(m.sleep_calls for m in scope.metrics)
    seconds = sum(m.sleep_seconds for m in scope.metrics)
    if calls < 3 or seconds < 300:
        return None
    return Finding(
        key="sleep_polling",
        area="time",
        title="Агент сам себя ставит на паузу",
        evidence=f"{call_word(calls)} с `sleep N` = {seconds / 60:.0f} мин чистого ожидания.",
        fix="Не поллить `sleep`: длинную команду запускать в background и ждать результата.",
        minutes=seconds / 60.0,
    )


def _long_tools(scope: Scope) -> Finding | None:
    calls = [c for m in scope.metrics for c in m.long_calls]
    capped = sum(min(c["seconds"] - 60, 1800) for c in calls)
    if len(calls) < 2 or capped < 180:
        return None
    worst = max(calls, key=lambda c: c["seconds"])
    return Finding(
        key="long_tools",
        area="time",
        title="Долгие команды держат поток",
        evidence=(
            f"{call_word(len(calls))} дольше минуты, лишние {capped / 60:.0f} мин. "
            f"Самый долгий {worst['seconds'] / 60:.0f} мин: `{worst['command']}`."
        ),
        fix="Длинную команду — в background с timeout; не ждать её в потоке.",
        minutes=capped / 60.0,
    )


def _aborted(scope: Scope) -> Finding | None:
    count = sum(m.aborts for m in scope.metrics)
    if count < 3:
        return None
    cost = sum(m.abort_cost for m in scope.metrics)
    seconds = sum(min(m.abort_seconds, 600) for m in scope.metrics)
    money = f"{usd(cost)} и " if cost > 0 else ""
    return Finding(
        key="aborted",
        area="quality",
        title="Шаги отменяются",
        evidence=(
            f"{steps_word(count)} отменено ({pct(count / max(scope.steps, 1))} всех), "
            f"{money}{seconds / 60:.0f} мин."
        ),
        fix="Отмена = агент пошёл не туда. Вместо ESC — steer-сообщение с поправкой.",
        money=cost,
        minutes=seconds / 60.0,
    )


def _provider_errors(scope: Scope) -> Finding | None:
    total = sum(sum(m.provider_errors.values()) for m in scope.metrics)
    if total < 3:
        return None
    counter: dict[str, int] = {}
    for m in scope.metrics:
        for name, n in m.provider_errors.items():
            counter[name] = counter.get(name, 0) + n
    top = sorted(counter.items(), key=lambda kv: -kv[1])[:2]
    minutes = sum(m.provider_error_seconds for m in scope.metrics) / 60.0
    detail = ", ".join(f"{name} ×{n}" for name, n in top)
    needs_key = bool({"provider.auth", "provider.quota"} & set(counter))
    return Finding(
        key="provider_errors",
        area="quality",
        title="Ошибки провайдера",
        evidence=f"{total} ошибок провайдера ({detail}), {minutes:.0f} мин.",
        fix="Проверить ключ, лимиты и сеть у провайдера." if needs_key else "Проверить сеть и повторы у провайдера.",
        minutes=minutes,
    )


def _failing_tool(scope: Scope) -> Finding | None:
    rows = []
    for m in scope.metrics:
        for name, calls in m.tool_calls.items():
            errors = m.tool_errors.get(name, 0)
            if calls >= 5 and errors / calls >= 0.1:
                rows.append((errors, name, calls))
    if not rows:
        return None
    rows.sort(reverse=True)
    errors, name, calls = rows[0]
    money = errors * scope.median_cost_per_step
    sample = ""
    for m in scope.metrics:
        if name in m.tool_error_samples:
            sample = m.tool_error_samples[name]
            break
    more = f" Ещё: {', '.join(r[1] for r in rows[1:3])}." if len(rows) > 1 else ""
    cost = f" ≈{usd(money)}" if money > 0 else ""
    return Finding(
        key="failing_tool",
        area="quality",
        title=f"Инструмент `{name}` падает",
        evidence=(
            f"{pct(errors / calls)} ({errors} из {calls}), ≈{steps_word(errors)} лишних{cost}."
            + (f" Первая ошибка: «{sample}»." if sample else "")
            + more
        ),
        fix=TOOL_FIXES.get(name, "Посмотреть текст ошибки: обычно дело в аргументе, а не в сбое."),
        money=money,
    )


def _duplicates(scope: Scope) -> Finding | None:
    dup = sum(m.dup_extra for m in scope.metrics)
    if dup < 3:
        return None
    seconds = sum(m.dup_seconds for m in scope.metrics)
    return Finding(
        key="duplicates",
        area="quality",
        title="Повторные вызовы",
        evidence=(
            f"{dup} повторных вызовов с теми же аргументами, "
            f"{seconds / 60:.0f} мин в них."
        ),
        fix="Повтор = результат не дошёл или не прочитан. Проверить усечение вывода.",
        minutes=seconds / 60.0,
    )


RULES = (
    _context,
    _step_outlier,
    _reasoning_share,
    _cache_miss,
    _sleep_polling,
    _long_tools,
    _aborted,
    _provider_errors,
    _failing_tool,
    _duplicates,
)


def collect(scope: Scope, minute_rate: float = MINUTE_RATE_DEFAULT) -> list[Finding]:
    findings = [f for rule in RULES if (f := rule(scope)) is not None]
    findings.sort(key=lambda f: -f.impact(minute_rate))
    return findings
