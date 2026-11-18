"""Measure time to first token of the voice model per settings variant, through our provider factory.

  python scripts/measure_first_token.py --dry-run                 # the plan, no request, no client
  python scripts/measure_first_token.py [--variants a,b=5] [--rounds 10] [--cap 80]   # LIVE: counted Claude requests

Results go to results/ttft/ttft-<UTC ts>.json (mode 600): numbers and names only, no reply text."""
import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # run as a script
from synapse.evals import ttft  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


class _Live:
    """The factory's async client for the variant's voice settings, streaming, with the counter on its request hook."""

    def __init__(self, name: str, counter: ttft.Counter, registry=None):
        from synapse.providers.factory import make_async_sdk
        v = ttft.VARIANTS[name]
        self._sdk = make_async_sdk("voice", agent=v.agent, registry=registry or ttft.make_registry(v))

        async def hook(request):
            counter.take()
        self._sdk._inner._client.event_hooks["request"].append(hook)

    def stream(self, **kw):  # BoundSDK has no stream(); the inner client's messages carries the role settings
        return self._sdk._inner.messages.stream(model=self._sdk.resolved.model, **kw)

    async def aclose(self):
        await self._sdk.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cap", type=int, default=80, help="hard request cap (default 80)")
    ap.add_argument("--rounds", type=int, default=10, help="samples per variant unless a=N is given")
    ap.add_argument("--variants", help=f"comma list, name or name=N; known: {', '.join(ttft.VARIANTS)}")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--out-dir", type=Path, default=ROOT / "results" / "ttft")
    ap.add_argument("--dry-run", action="store_true", help="print the plan; zero requests, no client built")
    a = ap.parse_args(argv)
    counts = ttft.parse_variants(a.variants, a.rounds)
    plan = ttft.make_plan(counts, a.seed)
    ttft.check_plan(plan, a.cap)  # refuses to start when the cap is below the plan
    from synapse.evals.harness import tool_schemas
    from synapse.prompts.registry import system_prompt
    agents = {ttft.VARIANTS[n].agent for n in counts}
    systems = {g: system_prompt(g).text for g in agents}
    tools = {g: tool_schemas(g) for g in agents}
    resolved = {n: ttft.resolve(ttft.VARIANTS[n]) for n in counts}  # the settings, as the factory will apply them
    print(ttft.plan_text(counts, a.cap, a.seed))
    for n, r in resolved.items():
        print(f"  {n}: model={r.model} kind={r.kind} thinking={r.thinking} effort={r.effort} caching={r.caching} retries={r.retries}")
    if a.dry_run:
        print("dry run: 0 requests made")
        return 0
    counter = ttft.Counter(a.cap)
    samples, stop = asyncio.run(ttft.run_plan(plan, lambda n, c: _Live(n, c), counter, systems=systems, tools=tools))
    summary = ttft.summarise(samples)
    print(ttft.table(summary))
    print(f"requests made: {counter.n} of cap {a.cap}" + (f"; stopped: {stop}" if stop else ""))
    path = ttft.write_results(a.out_dir, {"requests": counter.n, "cap": a.cap, "stopped": stop, "seed": a.seed,
                                          "p_rule": "nearest rank: sorted[ceil(p/100*n)-1]", "summary": summary,
                                          "samples": samples})
    print(f"wrote {path}")
    return 1 if stop else 0


if __name__ == "__main__":
    sys.exit(main())
