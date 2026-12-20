# Capacity: what limits concurrent calls

This page sizes the stack for 5000 concurrent voice calls. It names the unit of concurrency and the cost per call of each component, from code, the live stack and the load tests. Every number says where it came from: **measured**, **from code**, **extrapolated** (a small-N measurement scaled up) or **guess**.

No live call was made for it. The load ramps were blocked on the day by the swap guard (below), so the per-N curves still need a run.

## Sources

| Tag | Source |
|---|---|
| live | `podman stats` and `/proc/<pid>/smaps_rollup` in `synapse-agent-1`, idle, 2026-12-17 |
| usage | the agent's usage ledger (`/var/lib/usage/usage.db`), 102 test calls 2026-12-15 to 12-17, median 71 s per call |
| B1 | `tests/test_load_calls.py`, N=1 smoke |
| B2 | `tests/test_load_callstate.py`, N=1 smoke, SQLite: one call, 5 turns, 155 lock holds |
| B3 | `tests/test_load_speech.py`, concurrency 1 smoke: TTS one sentence, STT `synapse/workers/audio/tts_down.wav` (2.5 s) |

## Per component

| Component | Unit of concurrency | Cost per call (tag) | Limit on this Mac | Limit at scale |
|---|---|---|---|---|
| Agent worker | one OS process per call; prewarm runs in each (livekit-agents `worker.py:130-134`, `job_proc_lazy_main.py:242-256`) | idle job process 575 MB RSS, 250 MB private; 285 MB is shared copy-on-write with the forkserver (live). Our code 21 ms CPU per no-tool turn (B1). VAD runs 31 inferences/s for the whole call (code) | 5 replicas x 2 GiB. The load function reports memory only; it passes 0.7 after 1 to 2 calls per replica (idle 812 MB of 2 GiB, 0.4 GB per job plus the next warm one), so 5 to 10 calls (extrapolated) | memory: 5000 x 0.25 to 1 GB is 1.25 to 5 TB of RAM (extrapolated). The load function reports memory only and returns 0.0 with no cgroup memory limit, so such a host never reports full; CPU is never seen (`synapse/workers/faults.py:105-154`) |
| Call-state | one process, one DB connection, one RLock over every statement (`store.py:166-190`, `pgconn.py:28`); a singleton advisory lock stops a second process (`pgconn.py:384`) | 12 to 13 requests per turn: 4 speaking, 2 transcript, 4 partials (2 s of agent speech; 8 when B2 was measured), 2 record reads, a tool action (code, replayed in B2). One open directives long-poll per call (code). Lock hold p50 0.2 ms, p90 1.7 ms, 1.5 ms of lock per request (B2) | `MAX_CONCURRENT_CALLS=12` (`compose.yaml`), 2 CPUs (at 0.5 the quota ran out in 15% of its periods with 10 live calls and a record read took 0.19 s p50; 0.03 s with 3 calls) | cannot scale out as written. One lock at 1.5 ms per request: about 330 calls at one turn per 8 s with a full core (SQLite, extrapolated), lower on Postgres where the lock spans a network round trip per statement (not measured). 5000 calls make about 10k requests/s |
| LiveKit | one room per call, caller plus agent tracks | not measured | one UDP port, loopback `node_ip` (`deploy/livekit.yaml`), 1 CPU | a multi-node cluster with Redis; size by a ramp (guess) |
| STT (Whisper, mlx_audio) | one host process; one HTTP request per caller utterance (`agent.py:223-228`) | 0.85 s for 2.5 s of audio at concurrency 1 (B3) | about 3x real time on one process; concurrency behaviour not measured | 5000 calls x 0.3 caller speech share = 1500 audio s/s (guess on the share) |
| TTS (Kokoro) | ONNX container: one synthesis at a time (`deploy/tts/server.py:31`). MLX server: one host process | MLX: 0.53 s for 3.1 s of audio, 6x real time (B3) | ONNX: one sentence at a time across all calls. MLX: about 15 calls if it serialises (extrapolated) | 5000 x 0.4 agent speech share = 2000 audio s/s (guess on the share) |
| Claude | about 4 requests per turn: voice, guard, sentiment, quality; reviewer and summary per call (usage) | $0.0015 per 71 s test call median, p90 $0.0028 (usage) | the $20 cap; observers' $2 a day cap (`providers.toml`) | see below |
| Observer | one asyncio process, lanes drop when full (`control/service.py:23`) | 3 model requests per turn | 0.5 CPU | drops turns silently past its queue (code) |
| Langfuse, OTel | a batch exporter per job process, 1 s delay (`tracing.py:673-677`) | about 13 spans per no-tool turn, 17 with a tool (code) | web at 1.0 CPU, worker at 0.5 CPU, both weight 256 against the voice path's 2048 | about 8k spans/s at 5000 calls (extrapolated) |
| Memory | one process, one Qdrant client lock (`mem0_store.py:39`) | recall at start, 2 saves and 1 model request at end (code) | single writer | single writer at about 28 call starts/s (extrapolated) |

## Claude volume at 5000 calls

Assumptions (guess): one caller turn every 8 s per call, 3 min per call. That is 625 turns/s and about 28 new calls/s.

| Per turn (usage, means) | Requests | Input | Cache read | Cache write | Output | Cost |
|---|---|---|---|---|---|---|
| voice (Haiku 5.5) | 1 | 134 | 1498 | 454 | 118 | $0.000144 |
| guard, sentiment, quality | 3 | 738 | 1770 | 263 | 313 | $0.000281 |
| total | 4 | 872 | 3268 | 717 | 431 | $0.000425 |

- Requests: 625 x 4 = 2500/s, 150k per minute.
- Input tokens counted against a rate limit (input plus cache write): about 60M per minute. Cache reads: about 123M per minute. Output: about 16M per minute.
- Cost: about $960 an hour at 625 turns/s, $0.01 a call. The $20 cap lasts about 75 s at this load.
- Rate limits are per organization and tier. These figures need a custom limit; not checked.

## Sizing for 5000 calls

| Item | Count | Derivation |
|---|---|---|
| Agent RAM | 1.25 to 5.0 TB | 5000 x 0.25 GB private per idle job (live) up to 1 GB in a call (`compose.yaml:397` comment); in-call RSS not measured |
| Agent hosts | 28 to 112 (64 GB, 16 cores) | RAM bound: 44.8 GB usable per host at the 0.7 load threshold. CPU per call is a guess of 0.05 to 0.1 core (VAD plus 21 ms a turn), 250 to 500 cores |
| Call-state | redesign | one process and one lock serve about 330 calls (B2, extrapolated). Shard by call id, a connection pool, no singleton |
| Postgres | a pooled primary per shard | no pool today (`pgconn.py:28`); `max_connections=40` |
| LiveKit | not derivable | needs a ramp; plan for a cluster and a real UDP port range |
| STT | 1500 audio s/s | GPU count needs a batched Whisper benchmark; the Mac process gives 3 audio s/s |
| TTS | 2000 audio s/s | the Mac MLX process gives 6 audio s/s at concurrency 1; batched GPU numbers not measured |
| Claude | 150k requests/min, about 60M input tokens/min | above |
| Spend | about $960 per hour | above |

## First bottlenecks

- **This Mac:** the agent replicas. Each job process loads its own VAD, turn detector and imports after the fork (250 MB private idle). A 2 GiB replica reports itself full after 1 to 2 calls. Next is `MAX_CONCURRENT_CALLS=12`.
- **At scale:** call-state. It is single-instance by design and serialises every statement on one lock and one connection: about 330 calls on one core (extrapolated). The agent fleet's RAM is the largest hardware cost.

## Load tests

All three are `timing` and `slow`, so no tier and no CI runs them. Each writes JSON with p50, p90 and max per stage, and stops when swap in use passes 4096 MB.

```sh
SYNAPSE_PERF_OUT=calls.json .venv/bin/python -m pytest -m timing tests/test_load_calls.py       # N calls on one loop
SYNAPSE_PERF_OUT=state.json .venv/bin/python -m pytest -m timing tests/test_load_callstate.py   # call-state lock under N calls
SYNAPSE_PERF_OUT=speech.json .venv/bin/python -m pytest -m timing tests/test_load_speech.py     # real TTS and STT servers
```

`SYNAPSE_LOAD_N` (calls) and `SYNAPSE_LOAD_CONC` (speech) set the steps. `SYNAPSE_LOAD_SMOKE=1` runs one step only, whatever the swap, to check the code.

## What a live ramp must still verify

Run 1, 2, 4, 8, ... calls with a separate spend plan. At each step check:

- RSS and CPU of each job process during a call, and when the worker reports itself full.
- Cold spawn time for calls beyond the one warm process (`num_idle_processes=1`).
- Call-state request rate, lock wait and 503s with real partial and long-poll traffic.
- STT and TTS latency with calls speaking at once, and whether either server queues.
- LiveKit CPU per room and packet loss.
- Langfuse ingest lag, and whether observers drop turns.
- Claude 429s and the per-turn token mix on longer calls.
