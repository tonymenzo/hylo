"""LLM-callable wrappers around the Python combinators.

Each tool exposes one combinator. The agent passes a ``spec`` template
plus the iterable; the tool constructs a ``spec_factory`` that
interpolates ``{item}`` (or ``{value}``) into the spec's ``role_prompt``
and ``initial_message`` fields, then delegates to the Python combinator.

All tools return ``{"ok": True, "result": ...}`` on success and
``{"ok": False, "code": ..., "error": ...}`` on failure.
"""

from __future__ import annotations

from typing import Any, Callable

from hylo.combinators import (
    agent_critic,
    agent_divide,
    agent_ensemble,
    agent_filter,
    agent_fixed_point,
    agent_fold,
    agent_map,
    agent_pipeline,
    agent_race,
    agent_supervisor,
    agent_verify,
)
from hylo.errors import (
    BudgetExceeded,
    MaxDepthExceeded,
    ModelDenied,
    NoSuchAddress,
    SandboxViolation,
    Terminated,
    Timeout,
    ToolkitDenied,
    WorkersBusy,
)
from hylo.record import AgentSpec
from hylo.toolbase import parse_toolkits
from hylo.tools._base import (
    RuntimeField,
    StateField,
    StatelessRuntimeTool,
    resolve_token,
)


_TERSE_SUFFIX = (
    "\n\nIMPORTANT INSTRUCTIONS:\n"
    "1. The message you need to process is ALREADY SHOWN in this prompt "
    "(under 'You have N new message(s):'). Read it directly — do NOT "
    "call ``recv``, ``list_inbox``, or any other read tool.\n"
    "2. Compute the answer, then make ONE ``send`` call to the address "
    "in the message's ``reply_to`` field, with the result in ``body``.\n"
    "3. After the send returns ok, you are DONE. Reply with a single "
    "short sentence (one line) confirming completion. Do not narrate "
    "your reasoning.\n"
    "4. Whoever called you waits for that one reply and can grant you "
    "nothing meanwhile. If a tool you need is missing, say which in "
    "your reply instead of asking for it."
)

_SPEC_HELP = (
    "an object with ``role_prompt`` (required) and, as for Spawn, "
    "optional ``label``, ``responsibility``, ``model``, ``engine``, ``tools``, ``toolkits`` "
    "(drawn from what you hold), ``budget``, ``sandbox_dir`` and "
    "``permissions``"
)


def _spec_fields(template: dict[str, Any]) -> dict[str, Any]:
    """What a worker spec template carries besides its prompt and label:
    the fields ``Spawn`` takes, so a combinator's worker is as
    configurable as a spawned one. The runtime checks each at spawn
    (model policy, toolkit grants, sandbox, budget)."""
    return {
        "engine": template.get("engine") or "auto",
        "responsibility": template.get("responsibility") or "",
        "tools": list(template.get("tools") or []),
        "llm": template.get("llm") or "default",
        "model": template.get("model"),
        "budget": template.get("budget"),
        "sandbox_dir": template.get("sandbox_dir"),
        "permissions": dict(template.get("permissions") or {}),
        # Parsed per spec (inside the tool's error handling) so a
        # malformed grant surfaces as ``toolkit_denied``, not a crash.
        "toolkits": parse_toolkits(template.get("toolkits")) or None,
    }


def _build_factory(spec_template: dict[str, Any]) -> Callable[[Any], AgentSpec]:
    """Build a ``spec_factory`` from an LLM-supplied dict template.

    ``role_prompt`` and ``initial_message`` strings are
    ``str.format``-interpolated with the item (under ``{item}``) and
    (for fixed-point usage) ``{value}``. The role prompt is
    auto-augmented with a terseness clause so combinator workers don't
    drown the REPL in narration. The label is auto-suffixed with the
    worker's per-call index so siblings are distinguishable
    (``square-1``, ``square-2``, ...).
    """
    role_prompt = spec_template.get("role_prompt", "") or ""
    base_label = spec_template.get("label", "") or "worker"
    initial_message = spec_template.get("initial_message", "") or ""

    counter = {"n": 0}

    def factory(item: Any) -> AgentSpec:
        counter["n"] += 1
        return AgentSpec(
            role_prompt=_safe_format(role_prompt, item=item, value=item) + _TERSE_SUFFIX,
            label=f"{base_label}-{counter['n']}",
            initial_message=(
                _safe_format(initial_message, item=item, value=item)
                if initial_message
                else None
            ),
            **_spec_fields(spec_template),
        )

    return factory


def _build_spec(spec_template: dict[str, Any], label_suffix: str = "") -> AgentSpec:
    """Build a single ``AgentSpec`` from an LLM-supplied dict template.

    For HOFs where each spec is concrete (Race / Ensemble / Critic),
    so no per-item ``{item}`` interpolation is needed. ``label_suffix``
    is appended to keep parallel workers distinguishable.
    """
    label = spec_template.get("label", "") or "worker"
    if label_suffix:
        label = f"{label}-{label_suffix}"
    return AgentSpec(
        role_prompt=(spec_template.get("role_prompt", "") or "") + _TERSE_SUFFIX,
        label=label,
        initial_message=spec_template.get("initial_message", "") or None,
        **_spec_fields(spec_template),
    )


def _safe_format(template: str, **kwargs: Any) -> str:
    """``str.format`` that tolerates absent placeholders."""
    try:
        return template.format(**kwargs)
    except (IndexError, KeyError):
        return template


def _err(code: str, message: str) -> dict[str, Any]:
    return {"ok": False, "code": code, "error": message}


def _timeout_payload(exc: Timeout, stage: str) -> dict[str, Any]:
    """Convert a ``Timeout`` raised by the combinator helpers into a
    structured tool response so the agent can see which workers
    replied, which didn't, and what made it back."""
    payload: dict[str, Any] = {
        "ok": False,
        "code": "timeout",
        "stage": stage,
        "error": str(exc),
    }
    if exc.workers is not None:
        payload["workers"] = list(exc.workers)
    if exc.received is not None:
        payload["received"] = exc.received
    if exc.expected is not None:
        payload["expected"] = exc.expected
    if exc.partial is not None:
        payload["partial"] = list(exc.partial)
    return payload


# What the runtime refuses at spawn, as the code ``Spawn`` gives for it.
_REFUSALS: tuple[tuple[type[Exception], str], ...] = (
    (BudgetExceeded, "budget_exceeded"),
    (WorkersBusy, "workers_busy"),
    (ModelDenied, "model_denied"),
    (ToolkitDenied, "toolkit_denied"),
    (MaxDepthExceeded, "depth_exceeded"),
    (SandboxViolation, "invalid_sandbox"),
    (Terminated, "terminated"),
    (NoSuchAddress, "no_such_address"),
    (ValueError, "invalid_argument"),
)


def _run_combinator(
    token: str, stage: str, run: Callable[[Any, Any], dict[str, Any]]
) -> dict[str, Any]:
    """Run one combinator for the agent behind ``token`` and give its
    result, or the refusal, in the tools' ``{"ok": ...}`` shape."""
    resolved = resolve_token(token)
    if resolved is None:
        return _err("no_runtime", "tool is not bound to a runtime")
    runtime, caller = resolved
    if not getattr(runtime, "combinators", True):
        return _err(
            "combinators_off",
            "this session does not serve combinators (runtime.combinators); "
            "use Spawn, Send and WaitFor, or Call",
        )
    try:
        return {"ok": True, **run(runtime, caller)}
    except Timeout as e:
        return _timeout_payload(e, stage=stage)
    except tuple(kind for kind, _ in _REFUSALS) as e:
        return _err(next(code for kind, code in _REFUSALS if isinstance(e, kind)), str(e))


# ---------- Tool classes ----------

class AgentMapTool(StatelessRuntimeTool):
    """Map a worker spec over a list of items in parallel."""

    spec: dict = RuntimeField(description=f"Spec template for each worker: {_SPEC_HELP}.")
    items: list = RuntimeField(description="List of items to dispatch.")
    timeout_s: float = RuntimeField(
        default=60.0, description="Maximum seconds to wait for all replies."
    )
    max_concurrency: int | None = RuntimeField(
        default=None, description="Maximum active workers; omit for unlimited fan-out."
    )
    runtime_token: str = StateField(description="(internal) caller token.")

    def _run(self) -> dict[str, Any]:
        def run(runtime: Any, caller: Any) -> dict[str, Any]:
            return {"result": agent_map(
                runtime, caller, _build_factory(self.spec or {}), list(self.items or []),
                timeout_s=runtime.clip_to_deadline(float(self.timeout_s or 60.0)),
                max_concurrency=self.max_concurrency,
            )}
        return _run_combinator(self.runtime_token, "gather", run)


class AgentFoldTool(StatelessRuntimeTool):
    """Fold a worker spec over a list of items sequentially. Pass
    ``trace=True`` to also receive the per-step accumulator history
    — required when the chain of intermediate values is the value
    (narration, drift detection, progress UIs). Without ``trace``
    you only see the final accumulator."""

    spec: dict = RuntimeField(description=f"Spec template for each worker: {_SPEC_HELP}.")
    items: list = RuntimeField(description="List of items to fold.")
    init: Any = RuntimeField(description="Initial accumulator value.")
    timeout_s: float = RuntimeField(default=60.0, description="Maximum seconds.")
    trace: bool = RuntimeField(
        default=False,
        description=(
            "When true, return ``{result, trace}`` where ``trace`` is "
            "``[init, acc_after_step_0, ..., final]``. Lets you see "
            "every intermediate accumulator instead of just the last."
        ),
    )
    runtime_token: str = StateField(description="(internal) caller token.")

    def _run(self) -> dict[str, Any]:
        def run(runtime: Any, caller: Any) -> dict[str, Any]:
            result = agent_fold(
                runtime, caller, _build_factory(self.spec or {}), list(self.items or []),
                init=self.init,
                timeout_s=runtime.clip_to_deadline(float(self.timeout_s or 60.0)),
                trace=bool(self.trace),
            )
            if isinstance(result, dict) and "trace" in result:
                return {"result": result["result"], "trace": result["trace"]}
            return {"result": result}
        return _run_combinator(self.runtime_token, "gather", run)


class AgentFilterTool(StatelessRuntimeTool):
    """Filter items by spawning a worker per item and keeping truthy
    verdicts."""

    spec: dict = RuntimeField(description=f"Spec template for each worker: {_SPEC_HELP}.")
    items: list = RuntimeField(description="List of items to filter.")
    timeout_s: float = RuntimeField(default=60.0, description="Maximum seconds.")
    runtime_token: str = StateField(description="(internal) caller token.")

    def _run(self) -> dict[str, Any]:
        def run(runtime: Any, caller: Any) -> dict[str, Any]:
            return {"result": agent_filter(
                runtime, caller, _build_factory(self.spec or {}), list(self.items or []),
                timeout_s=runtime.clip_to_deadline(float(self.timeout_s or 60.0)),
            )}
        return _run_combinator(self.runtime_token, "gather", run)


class AgentFixedPointTool(StatelessRuntimeTool):
    """Iterate a worker spec on its own output until it converges."""

    spec: dict = RuntimeField(description=f"Spec template for each iteration: {_SPEC_HELP}.")
    seed: Any = RuntimeField(description="Initial value.")
    max_iters: int = RuntimeField(default=16, description="Maximum iterations.")
    timeout_s: float = RuntimeField(default=600.0, description="Maximum seconds.")
    runtime_token: str = StateField(description="(internal) caller token.")

    def _run(self) -> dict[str, Any]:
        def run(runtime: Any, caller: Any) -> dict[str, Any]:
            value, converged = agent_fixed_point(
                runtime, caller, _build_factory(self.spec or {}), self.seed,
                max_iters=int(self.max_iters or 16),
                timeout_s=runtime.clip_to_deadline(float(self.timeout_s or 600.0)),
            )
            return {"result": value, "converged": converged}
        return _run_combinator(self.runtime_token, "iterate", run)


class AgentRaceTool(StatelessRuntimeTool):
    """Race N specs on the same body; return the first reply, kill losers.

    Use when quality vs. latency is the tradeoff and you don't know which
    spec will give the best answer fastest — race haiku/sonnet/opus,
    race retrieval strategies, race reasoning approaches. Returns
    ``{winner_idx, result}`` so the caller can attribute the answer.
    """

    specs: list = RuntimeField(
        description=f"List of spec templates, one worker per spec. Each is {_SPEC_HELP}."
    )
    body: Any = RuntimeField(description="Body dispatched to every worker.")
    timeout_s: float = RuntimeField(
        default=60.0,
        description="Maximum seconds to wait for the first reply.",
    )
    runtime_token: str = StateField(description="(internal) caller token.")

    def _run(self) -> dict[str, Any]:
        specs_in = list(self.specs or [])
        if not specs_in:
            return _err("bad_args", "specs must be non-empty")

        def run(runtime: Any, caller: Any) -> dict[str, Any]:
            specs = [_build_spec(s or {}, label_suffix=str(i + 1))
                     for i, s in enumerate(specs_in)]
            winner_idx, winner_body = agent_race(
                runtime, caller, specs, self.body,
                timeout_s=runtime.clip_to_deadline(float(self.timeout_s or 60.0)),
            )
            return {"winner_idx": winner_idx, "result": winner_body}
        return _run_combinator(self.runtime_token, "race", run)


class AgentEnsembleTool(StatelessRuntimeTool):
    """Best-of-N synthesis: fan out N specs on the same body, hand all
    replies to an aggregator spec, return the aggregator's synthesis.

    Use when quality through diversity matters — generate N drafts and
    synthesize; ask N differently-prompted critics and aggregate the
    verdict; vote-based classification. The aggregator receives
    ``{"item": [reply1, ..., replyN], "reply_to": ...}`` and is free to
    vote, synthesize, or pick. Foundation for AgentQuorum and
    AgentTournament-shaped workflows.
    """

    specs: list = RuntimeField(
        description=f"List of spec templates for the parallel workers. Each is {_SPEC_HELP}."
    )
    body: Any = RuntimeField(description="Body dispatched to every worker.")
    aggregator_spec: dict = RuntimeField(
        description="Spec template for the agent that synthesizes the N replies."
    )
    timeout_s: float = RuntimeField(
        default=120.0,
        description="Maximum seconds for each stage (workers and aggregator).",
    )
    runtime_token: str = StateField(description="(internal) caller token.")

    def _run(self) -> dict[str, Any]:
        specs_in = list(self.specs or [])
        if not specs_in:
            return _err("bad_args", "specs must be non-empty")
        if not self.aggregator_spec:
            return _err("bad_args", "aggregator_spec is required")

        def run(runtime: Any, caller: Any) -> dict[str, Any]:
            worker_specs = [_build_spec(s or {}, label_suffix=str(i + 1))
                            for i, s in enumerate(specs_in)]
            agg_spec = _build_spec(self.aggregator_spec, label_suffix="agg")
            return {"result": agent_ensemble(
                runtime, caller, worker_specs, self.body, agg_spec,
                timeout_s=runtime.clip_to_deadline(float(self.timeout_s or 120.0)),
            )}
        return _run_combinator(self.runtime_token, "ensemble", run)


class AgentCriticTool(StatelessRuntimeTool):
    """Generator + critic refinement loop. Each iteration, a fresh
    generator (with accumulated critique as ``feedback``) produces an
    output, and a fresh critic reviews it against the task. Stops when
    the critic returns ``{"ok": true, "notes": ...}`` or after
    ``max_iters``. Returns the last output with ``converged``, ``iters``
    and ``critiques`` (every critic's notes, in order).

    Critic reply shape: dict ``{"ok": bool, "notes": str}``, JSON string
    of same shape, or plain text starting with ``ok``/``approved``/``lgtm``
    (case-insensitive) for approval. The real shape ``AgentFixedPoint``
    was reaching for — strict equality almost never fires on agent
    output; a critic that says "good enough" does. Common uses: writer
    + editor, code + linter, solution + verifier. Give the two specs
    different ``toolkits`` or ``model`` to keep the critic independent
    of the generator. Set ``keep_generator`` for long work, so one
    generator keeps its context across rounds; the critic is new each
    round either way.
    """

    generator_spec: dict = RuntimeField(
        description=f"Spec template for the agent that produces drafts: {_SPEC_HELP}."
    )
    critic_spec: dict = RuntimeField(
        description="Spec template for the agent that reviews drafts, of the same shape."
    )
    body: Any = RuntimeField(description="Task body handed to the generator.")
    max_iters: int = RuntimeField(
        default=5,
        description="Iteration cap (generator+critic counted as one iter).",
    )
    timeout_s: float = RuntimeField(
        default=300.0,
        description="Maximum seconds per generator or critic step.",
    )
    keep_generator: bool = RuntimeField(
        default=False,
        description=(
            "When true, one generator serves every round and keeps its "
            "context; it is sent the feedback again each round. Default: a "
            "fresh generator each round."
        ),
    )
    runtime_token: str = StateField(description="(internal) caller token.")

    def _run(self) -> dict[str, Any]:
        if not self.generator_spec or not self.critic_spec:
            return _err(
                "bad_args", "generator_spec and critic_spec are required"
            )

        def run(runtime: Any, caller: Any) -> dict[str, Any]:
            critiques: list[str] = []
            output, converged, iters = agent_critic(
                runtime, caller,
                _build_spec(self.generator_spec, label_suffix="gen"),
                _build_spec(self.critic_spec, label_suffix="crit"),
                self.body,
                max_iters=int(self.max_iters or 5),
                timeout_s=runtime.clip_to_deadline(float(self.timeout_s or 300.0)),
                critiques=critiques,
                keep_generator=bool(self.keep_generator),
            )
            return {"result": output, "converged": converged, "iters": iters,
                    "critiques": critiques}
        return _run_combinator(self.runtime_token, "critic", run)


class AgentSupervisorTool(StatelessRuntimeTool):
    """Supervised parallel map: like ``AgentMap``, but a worker whose
    engine errors is automatically torn down and respawned (same item,
    fresh agent) up to ``max_restarts`` times. Items that exhaust their
    restart budget come back in ``failed`` instead of sinking the whole
    fan-out.

    Use instead of ``AgentMap`` when workers are flaky (network tools,
    long chains, rate-limit-prone models) and partial progress matters
    more than fail-fast.
    """

    spec: dict = RuntimeField(description=f"Spec template for each worker: {_SPEC_HELP}.")
    items: list = RuntimeField(description="List of items to dispatch.")
    max_restarts: int = RuntimeField(
        default=2,
        description="Restart budget per item before it is marked failed.",
    )
    timeout_s: float = RuntimeField(
        default=120.0, description="Maximum seconds to wait for all replies."
    )
    runtime_token: str = StateField(description="(internal) caller token.")

    def _run(self) -> dict[str, Any]:
        def run(runtime: Any, caller: Any) -> dict[str, Any]:
            out = agent_supervisor(
                runtime, caller, _build_factory(self.spec or {}), list(self.items or []),
                max_restarts=int(self.max_restarts or 0),
                timeout_s=runtime.clip_to_deadline(float(self.timeout_s or 120.0)),
            )
            return {"result": out["results"], "restarts": out["restarts"],
                    "failed": out["failed"]}
        return _run_combinator(self.runtime_token, "supervise", run)


class AgentPipelineTool(StatelessRuntimeTool):
    """Run stages in sequence, each a different spec: the first gets
    ``body``, every later one the output of the stage before. Each stage
    receives ``{"item": <input>, "task": <body>, "stage": i, "reply_to":
    ...}`` and replies with its output.

    Use when the steps differ in kind (derive, then check, then write
    up) and each needs only the result of the one before. ``AgentFold``
    is for one kind of step over many items. Pass ``trace=True`` to get
    every stage's output.
    """

    specs: list = RuntimeField(
        description=f"Spec templates, one for each stage in order. Each is {_SPEC_HELP}."
    )
    body: Any = RuntimeField(description="Input to the first stage; every stage also sees it as ``task``.")
    timeout_s: float = RuntimeField(default=300.0, description="Maximum seconds for each stage.")
    trace: bool = RuntimeField(
        default=False,
        description="When true, also return ``trace``: ``[body, out_0, ..., final]``.",
    )
    runtime_token: str = StateField(description="(internal) caller token.")

    def _run(self) -> dict[str, Any]:
        specs_in = list(self.specs or [])
        if not specs_in:
            return _err("bad_args", "specs must be non-empty")

        def run(runtime: Any, caller: Any) -> dict[str, Any]:
            out = agent_pipeline(
                runtime, caller,
                [_build_spec(s or {}, label_suffix=str(i + 1)) for i, s in enumerate(specs_in)],
                self.body,
                timeout_s=runtime.clip_to_deadline(float(self.timeout_s or 300.0)),
                trace=True,
            )
            return out if self.trace else {"result": out["result"]}
        return _run_combinator(self.runtime_token, "pipeline", run)


class AgentVerifyTool(StatelessRuntimeTool):
    """An independent check as one call: two or more workers answer the
    same ``body`` without seeing each other, then a judge says whether
    their answers agree. Returns ``agree``, the judge's ``notes`` (what
    differs and by how much) and every worker's ``answers`` untouched.

    The judge receives ``{"item": [answers...], "task": body,
    "reply_to": ...}`` and replies ``{"agree": bool, "notes": str}``.
    The check is only as independent as the specs: give the workers
    different methods, tools or models, and say in the judge's role
    what counts as agreement (a tolerance, the same conclusion).
    ``AgentEnsemble`` blends answers into one; this compares them.
    """

    specs: list = RuntimeField(
        description=f"Two or more spec templates, one worker each. Each is {_SPEC_HELP}."
    )
    body: Any = RuntimeField(description="The task every worker answers.")
    judge_spec: dict = RuntimeField(
        description="Spec template for the agent that compares the answers, of the same shape."
    )
    timeout_s: float = RuntimeField(
        default=300.0, description="Maximum seconds for the workers, and again for the judge."
    )
    runtime_token: str = StateField(description="(internal) caller token.")

    def _run(self) -> dict[str, Any]:
        specs_in = list(self.specs or [])
        if len(specs_in) < 2:
            return _err("bad_args", "specs must hold at least two worker specs")
        if not self.judge_spec:
            return _err("bad_args", "judge_spec is required")

        def run(runtime: Any, caller: Any) -> dict[str, Any]:
            return agent_verify(
                runtime, caller,
                [_build_spec(s or {}, label_suffix=str(i + 1)) for i, s in enumerate(specs_in)],
                self.body,
                _build_spec(self.judge_spec, label_suffix="judge"),
                timeout_s=runtime.clip_to_deadline(float(self.timeout_s or 300.0)),
            )
        return _run_combinator(self.runtime_token, "verify", run)


class AgentDivideTool(StatelessRuntimeTool):
    """Divide, work, combine: a splitter agent turns ``body`` into parts,
    one worker takes each part in parallel, and a combiner makes one
    result of theirs. Returns ``result`` (the combiner's), ``parts`` and
    the workers' ``results``.

    The splitter receives ``{"item": body, "max_parts": n, "reply_to":
    ...}`` and must reply with a list of parts. Each worker receives
    ``{"item": part, ...}``; the combiner ``{"item": [results...],
    "parts": [...], "task": body, ...}``. Use when the task is too large
    for one agent and you don't know its parts yourself; when you do,
    ``AgentMap`` over your own list is simpler.
    """

    splitter_spec: dict = RuntimeField(
        description=f"Spec template for the agent that lists the parts: {_SPEC_HELP}."
    )
    spec: dict = RuntimeField(description="Spec template for each part's worker, of the same shape.")
    combiner_spec: dict = RuntimeField(
        description="Spec template for the agent that combines the workers' results."
    )
    body: Any = RuntimeField(description="The task to divide.")
    max_parts: int = RuntimeField(
        default=16, description="Most parts the splitter may return; more is refused."
    )
    max_concurrency: int | None = RuntimeField(
        default=None, description="Maximum workers at once; omit for all parts at once."
    )
    timeout_s: float = RuntimeField(
        default=300.0, description="Maximum seconds for each step: split, work, combine."
    )
    runtime_token: str = StateField(description="(internal) caller token.")

    def _run(self) -> dict[str, Any]:
        if not self.splitter_spec or not self.spec or not self.combiner_spec:
            return _err("bad_args", "splitter_spec, spec and combiner_spec are required")

        def run(runtime: Any, caller: Any) -> dict[str, Any]:
            return agent_divide(
                runtime, caller,
                _build_spec(self.splitter_spec, label_suffix="split"),
                _build_factory(self.spec),
                _build_spec(self.combiner_spec, label_suffix="combine"),
                self.body,
                timeout_s=runtime.clip_to_deadline(float(self.timeout_s or 300.0)),
                max_parts=int(self.max_parts or 16),
                max_concurrency=self.max_concurrency,
            )
        return _run_combinator(self.runtime_token, "divide", run)


COMBINATOR_TOOL_CLASSES = (
    AgentMapTool,
    AgentFoldTool,
    AgentFilterTool,
    AgentFixedPointTool,
    AgentRaceTool,
    AgentEnsembleTool,
    AgentCriticTool,
    AgentSupervisorTool,
    AgentPipelineTool,
    AgentVerifyTool,
    AgentDivideTool,
)


def build_combinator_tools(token: str) -> list[StatelessRuntimeTool]:
    return [cls(runtime_token=token) for cls in COMBINATOR_TOOL_CLASSES]
