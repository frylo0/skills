"""Per-session and per-scope metrics. No formatting, no findings, no I/O."""
from __future__ import annotations

import json
import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from .loader import Session

# Everything above this many prompt tokens per call is treated as "fat context".
CEILING_TOKENS = 50_000
# Fallback $/token, used only when the database has no priced rows to fit.
DEFAULT_PRICES = {"input": 18.0e-6, "cache_read": 0.45e-6, "output": 82.0e-6}


def tokens_of(message: dict) -> dict:
    t = message.get("tokens") or {}
    cache = t.get("cache") or {}
    return {
        "input": int(t.get("input") or 0),
        "cache_read": int(cache.get("read") or 0),
        "cache_write": int(cache.get("write") or 0),
        "output": int(t.get("output") or 0),
        "reasoning": int(t.get("reasoning") or 0),
    }


def text_tokens(text: str) -> int:
    return len(text or "") // 4


@dataclass
class SessionMetrics:
    sid: str
    root: str
    title: str
    directory: str
    agent: str
    model: str
    started: int
    ended: int

    steps: int = 0
    fresh_in: int = 0
    cache_read: int = 0
    cache_write: int = 0
    out: int = 0
    reasoning: int = 0
    cost: float = 0.0
    prompts: list[int] = field(default_factory=list)
    ttft_ms: list[int] = field(default_factory=list)
    gen_ms: list[int] = field(default_factory=list)
    positive_delta: int = 0

    tool_calls: Counter = field(default_factory=Counter)
    tool_errors: Counter = field(default_factory=Counter)
    tool_seconds: Counter = field(default_factory=Counter)
    tool_out_chars: Counter = field(default_factory=Counter)
    tool_error_samples: dict = field(default_factory=dict)
    tool_samples: dict = field(default_factory=dict)

    sleep_calls: int = 0
    sleep_seconds: float = 0.0
    long_calls: list = field(default_factory=list)

    compactions: int = 0
    aborts: int = 0
    abort_cost: float = 0.0
    abort_seconds: float = 0.0
    provider_errors: Counter = field(default_factory=Counter)
    provider_error_seconds: float = 0.0
    error_finish: int = 0

    dup_extra: int = 0
    dup_seconds: float = 0.0

    user_text_tokens: int = 0
    user_files_tokens: int = 0
    user_skills_tokens: int = 0

    static_tokens: int = 0
    static_parts: dict = field(default_factory=dict)

    flags: set = field(default_factory=set)

    @property
    def prompt_volume(self) -> int:
        return self.fresh_in + self.cache_read

    @property
    def generated(self) -> int:
        return self.out + self.reasoning

    @property
    def cost_per_step(self) -> float:
        return self.cost / self.steps if self.steps else 0.0


def _tool_seconds(part: dict) -> float:
    t = part.get("time") or {}
    ran = t.get("ran") or part.get("_created")
    done = t.get("completed") or part.get("_updated")
    if not ran or not done:
        return 0.0
    return max(0.0, (done - ran) / 1000.0)


def _tool_command(part: dict) -> str:
    state = part.get("state") or {}
    inp = state.get("input") or {}
    cmd = inp.get("command")
    if isinstance(cmd, str):
        return cmd
    return json.dumps(inp, ensure_ascii=False, sort_keys=True)


def _static_breakdown(s: Session, blobs: dict) -> dict:
    parts: dict[str, int] = {}
    for name, digest in (s.initial_values or {}).items():
        raw = blobs.get(digest)
        if not raw:
            continue
        try:
            value = json.loads(raw)
            if isinstance(value, str):
                raw = value
        except (TypeError, ValueError):
            pass
        parts[str(name)] = len(raw) // 4
    return parts


def session_metrics(s: Session, blobs: dict) -> SessionMetrics:
    m = SessionMetrics(
        sid=s.id,
        root=s.root_id,
        title=s.title,
        directory=s.directory,
        agent="-",
        model="-",
        started=s.time_created,
        ended=s.time_updated,
    )

    seen_calls: Counter = Counter()
    agents: Counter = Counter()
    models: Counter = Counter()

    for msg in s.messages:
        kind = msg["type"]
        data = msg["data"] or {}

        if kind == "compaction":
            m.compactions += 1
            continue

        if kind == "user":
            m.user_text_tokens += text_tokens(data.get("text") or "")
            for f in data.get("files") or []:
                payload = f.get("data") or ""
                m.user_files_tokens += (len(payload) * 3 // 4) // 4
            for sk in data.get("skills") or []:
                m.user_skills_tokens += text_tokens(sk.get("text") or "")
            continue

        if kind != "assistant":
            continue

        m.steps += 1
        tok = tokens_of(data)
        m.fresh_in += tok["input"]
        m.cache_read += tok["cache_read"]
        m.cache_write += tok["cache_write"]
        m.out += tok["output"]
        m.reasoning += tok["reasoning"]
        m.cost += float(data.get("cost") or 0.0)

        model = (data.get("model") or {}).get("id")
        if model:
            models[str(model)] += 1
        agent = data.get("agent")
        if agent:
            agents[str(agent)] += 1

        prompt = tok["input"] + tok["cache_read"]
        if prompt:
            m.prompts.append(prompt)

        times = data.get("time") or {}
        created = times.get("created") or msg["created"]
        first = times.get("firstToken")
        completed = times.get("completed") or created
        if first:
            m.ttft_ms.append(max(0, first - created))
        else:
            m.flags.add("no_first_token")
        if first and completed:
            m.gen_ms.append(max(0, completed - first))

        err = data.get("error") or {}
        if err.get("type") == "aborted":
            m.aborts += 1
            m.abort_cost += float(data.get("cost") or 0.0)
            m.abort_seconds += max(0, (completed - created) / 1000.0)
        elif err:
            m.provider_errors[str(err.get("type") or "unknown")] += 1
            m.provider_error_seconds += max(0, (completed - created) / 1000.0)
        if data.get("finish") == "error":
            m.error_finish += 1

        for part in s.parts.get(msg["id"], []):
            name = str(part.get("name") or "?")
            state = part.get("state") or {}
            status = state.get("status") or "?"
            seconds = _tool_seconds(part)
            out_chars = sum(
                len(c.get("text") or "")
                for c in (state.get("content") or [])
                if isinstance(c, dict)
            )

            m.tool_calls[name] += 1
            m.tool_seconds[name] += seconds
            m.tool_out_chars[name] += out_chars

            command = _tool_command(part)
            m.tool_samples.setdefault(name, command)

            if status == "error":
                m.tool_errors[name] += 1
                message = str((state.get("error") or {}).get("message") or "")
                m.tool_error_samples.setdefault(name, message[:160])

            if name in ("shell", "execute") and "sleep " in command:
                m.sleep_calls += 1
                m.sleep_seconds += seconds
            elif seconds >= 60:
                m.long_calls.append({"name": name, "seconds": seconds, "command": command[:160]})

            fingerprint = (name, json.dumps(state.get("input") or {}, sort_keys=True, ensure_ascii=False))
            if fingerprint in seen_calls:
                m.dup_seconds += seconds
            seen_calls[fingerprint] += 1

    m.dup_extra = sum(n - 1 for n in seen_calls.values() if n > 1)
    m.agent = agents.most_common(1)[0][0] if agents else (s.agent or "-")
    m.model = models.most_common(1)[0][0] if models else "-"

    if not m.prompts:
        return m

    m.static_parts = _static_breakdown(s, blobs)
    if m.static_parts:
        m.static_tokens = sum(m.static_parts.values())
    else:
        m.static_tokens = max(0, m.prompts[0] - m.user_text_tokens - m.user_files_tokens)
        m.static_parts = {"<first prompt>": m.static_tokens}
        m.flags.add("static_estimate")

    for prev, cur in zip(m.prompts, m.prompts[1:]):
        m.positive_delta += max(0, cur - prev)

    return m


def _solve3(rows: list[tuple[tuple[float, float, float], float]]):
    """Least squares for cost = a*in + b*cache + c*gen, with a tiny ridge."""
    n = 3
    a = [[0.0] * n for _ in range(n)]
    b = [0.0] * n
    for x, y in rows:
        for i in range(n):
            b[i] += x[i] * y
            for j in range(n):
                a[i][j] += x[i] * x[j]
    for i in range(n):
        a[i][i] += 1e-9
    for i in range(n):
        pivot = max(range(i, n), key=lambda k: abs(a[k][i]))
        if abs(a[pivot][i]) < 1e-15:
            return None
        a[i], a[pivot] = a[pivot], a[i]
        b[i], b[pivot] = b[pivot], b[i]
        for k in range(i + 1, n):
            f = a[k][i] / a[i][i]
            for j in range(i, n):
                a[k][j] -= f * a[i][j]
            b[k] -= f * b[i]
    out = [0.0] * n
    for i in reversed(range(n)):
        out[i] = (b[i] - sum(a[i][j] * out[j] for j in range(i + 1, n))) / a[i][i]
    return out


def estimate_prices(sessions: list[Session]) -> tuple[dict, dict]:
    """Fit per-model prices from stored cost; return (blended, per-model)."""
    rows_by_model: dict[str, list] = defaultdict(list)
    tokens_by_model: Counter = Counter()
    cost_by_model: Counter = Counter()
    for s in sessions:
        for msg in s.messages:
            if msg["type"] != "assistant":
                continue
            data = msg["data"] or {}
            tok = tokens_of(data)
            gen = tok["output"] + tok["reasoning"]
            volume = tok["input"] + tok["cache_read"] + gen
            if volume == 0:
                continue
            key = str((data.get("model") or {}).get("id") or "?")
            tokens_by_model[key] += volume
            cost_by_model[key] += float(data.get("cost") or 0.0)
            cost = float(data.get("cost") or 0.0)
            if cost > 0:
                rows_by_model[key].append(((tok["input"], tok["cache_read"], gen), cost))

    names = ("input", "cache_read", "output")
    fits: dict[str, dict] = {}
    for key, rows in rows_by_model.items():
        if len(rows) < 30:
            continue
        coef = _solve3(rows)
        if coef and all(c >= 0 for c in coef):
            fits[key] = dict(zip(names, coef))

    total = Counter()
    weighted = Counter()
    for key, coef in fits.items():
        rows = rows_by_model[key]
        vol = [0, 0, 0]
        for x, _ in rows:
            for i in range(3):
                vol[i] += x[i]
        for i in range(3):
            total[i] += vol[i]
            weighted[i] += coef[names[i]] * vol[i]

    blended = dict(DEFAULT_PRICES)
    for i, name in enumerate(names):
        if total[i]:
            blended[name] = weighted[i] / total[i]

    per_model: dict[str, dict] = {}
    zero = {name: 0.0 for name in names}
    for key, volume in tokens_by_model.items():
        if key in fits:
            per_model[key] = fits[key]
        elif cost_by_model[key] <= 0 and volume > 0:
            per_model[key] = dict(zero)
    return blended, per_model


@dataclass
class RootStats:
    root: str
    title: str
    steps: int = 0
    cost: float = 0.0
    prompts: list[int] = field(default_factory=list)


@dataclass
class Scope:
    label: str
    metrics: list[SessionMetrics]
    prices: dict
    roots: list[RootStats]
    model_prices: dict = field(default_factory=dict)

    def price(self, model: str, kind: str = "cache_read") -> float:
        prices = self.model_prices.get(model)
        if prices is not None:
            return float(prices.get(kind, 0.0))
        return float(self.prices.get(kind, 0.0))

    @property
    def priced(self) -> bool:
        return self.cost > 0

    @property
    def steps(self) -> int:
        return sum(m.steps for m in self.metrics)

    @property
    def cost(self) -> float:
        return sum(m.cost for m in self.metrics)

    @property
    def prompt_volume(self) -> int:
        return sum(m.prompt_volume for m in self.metrics)

    @property
    def fresh_in(self) -> int:
        return sum(m.fresh_in for m in self.metrics)

    @property
    def cache_read(self) -> int:
        return sum(m.cache_read for m in self.metrics)

    @property
    def out(self) -> int:
        return sum(m.out for m in self.metrics)

    @property
    def reasoning(self) -> int:
        return sum(m.reasoning for m in self.metrics)

    @property
    def compactions(self) -> int:
        return sum(m.compactions for m in self.metrics)

    @property
    def prompts(self) -> list[int]:
        return [p for m in self.metrics for p in m.prompts]

    @property
    def median_cost_per_step(self) -> float:
        vals = [r.cost / r.steps for r in self.roots if r.steps >= 5 and r.cost > 0]
        return statistics.median(vals) if vals else 0.0

    @property
    def median_prompt(self) -> int:
        vals = self.prompts
        return int(statistics.median(vals)) if vals else 0

    @property
    def peak_prompt(self) -> int:
        vals = self.prompts
        return max(vals) if vals else 0

    @property
    def static_total(self) -> int:
        return sum(m.static_tokens * m.steps for m in self.metrics)

    @property
    def static_parts(self) -> dict:
        names = {n for m in self.metrics for n in m.static_parts}
        out = {}
        for name in names:
            vals = [m.static_parts.get(name, 0) for m in self.metrics if m.static_parts]
            out[name] = int(statistics.median(vals)) if vals else 0
        return out

    @property
    def positive_delta(self) -> int:
        return sum(m.positive_delta for m in self.metrics)

    @property
    def tool_out_tokens(self) -> int:
        return sum(sum(m.tool_out_chars.values()) for m in self.metrics) // 4

    @property
    def tool_out_by_name(self) -> Counter:
        out = Counter()
        for m in self.metrics:
            for name, chars in m.tool_out_chars.items():
                out[name] += chars // 4
        return out

    @property
    def growth_cost(self) -> float:
        """Cost of re-reading context growth, using each token's remaining steps."""
        price = self.prices["cache_read"]
        total = 0.0
        for m in self.metrics:
            size = len(m.prompts)
            for i in range(1, size):
                delta = max(0, m.prompts[i] - m.prompts[i - 1])
                total += delta * (size - i) * price
        return total

    def roots_by_cost(self) -> list[RootStats]:
        return sorted(self.roots, key=lambda r: -r.cost)


def build_scope(
    label: str,
    metrics: list[SessionMetrics],
    prices: dict,
    model_prices: dict | None = None,
) -> Scope:
    roots: dict[str, RootStats] = {}
    for m in metrics:
        r = roots.setdefault(m.root, RootStats(root=m.root, title=m.title))
        r.steps += m.steps
        r.cost += m.cost
        r.prompts.extend(m.prompts)
        if m.root == m.sid:
            r.title = m.title
    return Scope(
        label=label,
        metrics=metrics,
        prices=prices,
        roots=list(roots.values()),
        model_prices=model_prices or {},
    )
