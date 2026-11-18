# Adopted patterns

This file lists each pattern Synapse takes from the 32 open-source repos studied on 2026-11-12. For each one it gives the source, the licence and what Synapse changed. Decision records in [decisions/](decisions/README.md) explain the choices.

**Licence rule.** Code may be reused only from MIT or Apache-2.0 repos, with attribution: a header comment naming the repo, file, licence and date. AGPL repos, repos with no LICENSE file and enterprise-licensed folders (onyx `backend/ee`, `web/src/app/ee`, `web/src/ee`) are ideas only. LiveKit's own models (the turn detector and similar) have a separate MODEL_LICENSE. They may be used only with LiveKit Agents, which is how Synapse uses them.

**Evidence level.** Every source was read in a cloned repo and never run. Line ranges come from the research notes. The synthesis spot-checked a few of them; the rest are carried over unchecked. No code has been copied into Synapse so far, so no file carries an attribution header yet.

**Columns.** "Reuse" is what the licence allows. "Status" is one of: built; built before the research, which corroborates it; adopted in the design; or planned for piece N. The research was cloned on 2026-11-12. Rows marked "built before the research" were not taken from the cited repo.

Short names: agents = livekit/agents; examples = livekit-examples/python-agents-examples; hudasaleh = hudasaleh97188/livekit-voice-agents; shipvoice = mahimairaja/livekit-starter (now mahimailabs/shipvoice); simulator = quangdang46/livekit_agent_simulator; policy-rag = hanieljacob/policy-rag-mcp.

## Handoffs and tasks

| Pattern | Source | Licence | Reuse | How Synapse uses or changes it | Status |
|---|---|---|---|---|---|
| Handoff by a tool that returns the next `Agent` | agents `voice/generation.py:1195-1250`, `voice/agent_session.py:1967-2016` | Apache-2.0 | code with attribution | Used through the framework API. Never by a marker string | planned for piece 4 |
| Reuse speech streams across a handoff | agents `voice/agent_activity.py:1111-1199` | Apache-2.0 | code with attribution | One speech-to-text and one turn detector for all agents. Latency gain unverified | planned for piece 4 |
| Drop tool calls from the context handed over | agents `examples/hotel_receptionist/context.py:1-18`; hudasaleh `examples/livekit_advanced_agent.py:65-68` | Apache-2.0; MIT | code with attribution | Adds a running summary, a state note and a token cap. hudasaleh passes full history | planned for piece 4 |
| New agent answers the pending request, no re-ask | hudasaleh `livekit_advanced_agent.py:56-63` | MIT | code with attribution | `on_enter` starts a reply | planned for piece 4 |
| Hop limit | livelink `runner.py:223-300` (`max_handoffs=10`) | MIT | code with attribution | Counted and refused in the call-state service. Value set from measurement | planned for piece 4 |
| Interrupted handoff reported as failed | agents `voice/generation.py:1253-1262` | Apache-2.0 | code with attribution | A test covers the case | planned for piece 4 |
| Text-only handoff tests | hudasaleh `tests/test_desk_behaviour.py:30-56`; agents `voice/run_result.py`, `evals/judge.py` (`handoff_judge`) | MIT; Apache-2.0 | code with attribution | Right specialist, no re-ask, hop limit refuses | planned for piece 4 |
| Bounded step with a typed result | agents `voice/agent.py:890-1166` (`AgentTask`) | Apache-2.0 | code with attribution | The confirmation sequence and the date-of-birth step | built in piece 11 |
| Multi-step intake | agents `beta/workflows/task_group.py:46-201` (`TaskGroup`) | Apache-2.0 | code with attribution | Voice verification flow. Ready-made date-of-birth and card tasks not used | built in piece 11 |
| Pending value as proof of consent | AIReceptionist `agent.py:1841-1948` | AGPL-3.0 | ideas only | Request, spoken read-back, strict yes, confirm, act (decided 2026-11-10) | built before the research, which corroborates it |
| Filler line when a tool is slow | voizy `tools.py:72-84` (600 ms, "still working" at 4 s) | Apache-2.0 | code with attribution | Starts from those values, tuned on real calls | planned for piece 4 |
| Overlap a handoff line with the next agent's first model request | agents `voice/agent_activity.py:3649,3790` (a reply's inference starts before the reply is authorised to play) | Apache-2.0 | ideas only | The transfer line is the new agent's own first `say`, queued ahead of its `generate_reply`, so the request runs while the line plays (decision 0049). Built before the research found it, from the measured silence | built |
| Constant lines synthesised once and replayed | agents `voice/agent_activity.py:1743-1760` (`say(audio=...)` plays pre-made audio) | Apache-2.0 | ideas only | A cache inside the text-to-speech object under the library's sentence splitting, so fillers and the model-trouble line use it too; warmed once in the main process into a private directory (decision 0049) | built |

## Guardrails

| Pattern | Source | Licence | Reuse | How Synapse uses or changes it | Status |
|---|---|---|---|---|---|
| Policy checked in tool code, not in prompts | AIReceptionist `agent.py:2234-2275`; hudasaleh `orders.py:10-20` | AGPL-3.0; MIT | ideas only; code with attribution | In the call-state service, behind every bank action (commit 73ddd02, 2026-11-11) | built before the research, which corroborates it |
| Untrusted data quoted as reference, not instructions | voizy `knowledge.py:34-44` | Apache-2.0 | code with attribution | `quote_untrusted` for caller speech, memory and tool results (commit 54087bd, 2026-11-11). Flagged tool results are withheld | built before the research, which corroborates it |
| Guard in `on_user_turn_completed`; `StopResponse` skips the reply | agents `voice/agent.py:344-352`, `voice/agent_activity.py:3016-3101` | Apache-2.0 | code with attribution | Hook runs the heuristic screen. Today it quotes flagged speech. Blocking is in the design | built (quoting); blocking not assigned to a piece |
| Divert one utterance from speech-to-text | agents `voice/agent.py:374-406` (`stt_node`), `tests/test_agent_nodes.py` | Apache-2.0 | code with attribution | `divert_secret` hands a spoken date to code and passes a placeholder on; preemptive generation off, `turn_detection="vad"` (decision 0064-stt-node-diversion) | built |
| Rails fail closed on error | NeMo Guardrails `llmrails.py:2040-2049` | Apache-2.0 | code with attribution | Screen error blocks. Guard error or timeout refuses state-changing actions | adopted in the design |
| Speculative rail beside the model | NeMo `guardrails-configuration.mdx:317-330` | Apache-2.0 | code with attribution | Model guard runs beside the reply. Only state-changing actions wait for it | planned for piece 9 |
| Sentence-buffered output filter in `llm_node` | examples `docs/examples/llm_powered_content_filter/llm_powered_content_filter.py:73-115` | no LICENSE file | ideas only | Regex only, no model call. Fixed apology on error | planned for piece 7 |
| Check output before release (`stream_first=False`) | NeMo `output-rail-streaming.mdx` | Apache-2.0 | code with attribution | Speech is blocked, not followed, by the check | planned for piece 7 |
| Observer agent beside the call | examples `complex-agents/doheny-surf-desk/agents/observer_agent.py:55-301`; dev-day-demos `call-moderation/moderation-agent/src/agent.py:234-266` | no LICENSE file | ideas only | Observers feed a supervisor with a fixed intervention list. Lock goes through call state | planned for piece 9 |
| Small safety classifier | GLiGuard README | Apache-2.0 | code with attribution | Candidate only. Moves on-path only if a CPU spike shows it is fast | planned (spike) |
| Startup check of required tools | AIReceptionist `agent.py:458-480` | AGPL-3.0 | ideas only | A missing dependency or setting stops startup | adopted in the design |

## Tokens and context

| Pattern | Source | Licence | Reuse | How Synapse uses or changes it | Status |
|---|---|---|---|---|---|
| Compaction trigger, tail and safe cuts | onyx `backend/onyx/agents/compaction.py:31-37, 187-216`; `agents/runtime.py:1735-1864` | MIT outside `ee/` | code with attribution | Starting values only. Own summary call. Anthropic token counts, not `cl100k_base` | planned for piece 5 |
| Cacheable prefix first, per-request data last | onyx `backend/onyx/chat/prompt_utils.py:626-648` | MIT outside `ee/` | code with attribution | Shared style and untrusted-data rules as an identical first block in every agent | planned for piece 5 |
| Opt-in Anthropic prompt caching | agents `livekit-plugins-anthropic/.../llm.py:264-283, 340-391` | Apache-2.0 | code with attribution | `caching="ephemeral"`. Cache hits measured per agent | planned for piece 5 |
| Usage tagged with the active agent label | agents `metrics/usage.py:21-52`; `agent_session.py:1947-1953` | Apache-2.0 | code with attribution | Summariser and each observer get their own model instance. Per-agent totals must add up to the call total | planned for piece 5 |
| Lean tool results and capped passages | voizy `agent_config.py:161` (2,000 chars); `knowledge.py:34-44` (2,400 chars) | Apache-2.0 | code with attribution | Tools return only needed fields. At most three trimmed passages | adopted in the design |

## Retrieval, refusal and citations

| Pattern | Source | Licence | Reuse | How Synapse uses or changes it | Status |
|---|---|---|---|---|---|
| Heading-path chunks with a `title > heading` label | policy-rag `ragmcp/chunking.py:44-155` | no LICENSE file | ideas only | Re-implemented. The label is indexed and spoken as the source | built (piece 8a) |
| Keyword plus vectors fused with RRF | policy-rag `index.py:54-144` | no LICENSE file | ideas only | SQLite FTS5 plus a local embedder. Kept only if it beats keyword-only | built (piece 8a) |
| Refusal gate before any model call | policy-rag `pipeline.py:90-118`; ragflow `internal/service/chat_pipeline.go:887-935` | no LICENSE file; Apache-2.0 | ideas only; code with attribution | Fixed refusal spoken by code. Threshold tuned on the tuning split, then measured once on the held-out split (decision 0036) | built (piece 8a) |
| Citation markers checked against the retrieved set | policy-rag `pipeline.py:120-148` | no LICENSE file | ideas only | An answer with no valid marker is replaced by the refusal, not returned | built (piece 8a) |
| Hold back a partial marker while streaming | onyx `backend/onyx/chat/citation_processor.py:380-442`; ragflow `internal/service/citation.go:393-427` | MIT outside `ee/`; Apache-2.0 | code with attribution | Markers stripped before text-to-speech | built (piece 8a) |
| Speech only after a citation | stimm `examples/digital-twin/twin.py` (`_sentences`; line range not recorded) | MIT | code with attribution | Sentences held until a valid marker. Only the refusal is spoken if none appears | planned for piece 8 |
| Prefetch retrieval in the turn hook, gated by "worth searching" | voizy `knowledge.py:28-31, 88-104` | Apache-2.0 | code with attribution | One of two placements in a spike against the 1.5 s target | planned for piece 8 |
| Retrieval injected in an `llm_node` override | livekit-rag-voice-agent `agent.py:61-88` | MIT | code with attribution | The other placement in the spike. Whether it persists passages is unverified | planned for piece 8 |

## Evals and testing

| Pattern | Source | Licence | Reuse | How Synapse uses or changes it | Status |
|---|---|---|---|---|---|
| Faithfulness in two calls: extract claims, check each | ragas `metrics/_faithfulness.py:182-214` | Apache-2.0 | code with attribution | Re-implemented with a Claude judge that answers through a forced tool call, checked by a strict schema | built (piece 5a) |
| Score under threshold fails; `flaky` warns | deepeval `evaluate/evaluate.py:85-206` | Apache-2.0 | code with attribution | Plain pytest. `flaky` warns only and excuses only a soft fail; repetition is not built (piece 10). An empty reply is always a hard fail. In faithfulness an empty answer scores 0; the fixed refusal, when the case expects one, scores 1 | built (piece 5a) |
| A correct refusal counts as grounded | trulens `templates/rag.py:42-100` | MIT | code with attribution | Rule in code: a reply equal to the expected refusal skips the faithfulness judge calls. The behaviour judge still runs before it | built (piece 5a) |
| Four outcomes: hard, ungraded, soft, pass | simulator `suite.py:28-110` | MIT | code with attribution | A judge outage is ungraded, never a pass | built (piece 5a) |
| Retrieval metrics with abstention and false abstention | policy-rag `run_eval.py` | no LICENSE file | ideas only | Gate exits non-zero. policy-rag's always returns 0 (`:165`) | built (piece 8a) |
| Scripted caller steps; the model only phrases | simulator `caller_contract/dsl.py:1-65`, `validator.py` | MIT | code with attribution | Claude phrases; Synapse's own caller speaks through text-to-speech | planned for piece 10 |
| Grade on final state, not only a judge | agents `examples/hotel_receptionist/agent.py:76-114` | Apache-2.0 | code with attribution | Graded on call state and bank state | planned for piece 10 |
| Grade on state, not on a judge | agents `examples/hotel_receptionist/agent.py:76-114` | Apache-2.0 | ideas only | The recall test passes on the memory service's access line and stored rows | built in piece 3 |
| Repeat flaky paths, pass at k | simulator `ops.py` (about 471-585) | MIT | code with attribution | Flaky paths pass when k of n runs pass | planned for piece 10 |

## Deployment and security

| Pattern | Source | Licence | Reuse | How Synapse uses or changes it | Status |
|---|---|---|---|---|---|
| Hardened compose: `read_only`, `cap_drop: [ALL]`, `no-new-privileges`, tmpfs `/tmp`, `${VAR:?}` secrets | voizy `docker-compose.yml:36-98` | Apache-2.0 | code with attribution | Adds a health check for the agent, which voizy lacks | planned for piece 1 |
| Langfuse official compose file | langfuse/langfuse `docker-compose.yml` at `v4.79.0` | MIT | code with attribution | Removed the gateway, the extra ports, the default credentials and the media endpoint; hardened every service; stores on a private `lfdata` network, web and worker also on `offline`; Redis 8.10 and PostgreSQL 18.7 (decision 0048) | built |
| One-shot migration, others wait on `service_completed_successfully` | voizy `docker-compose.yml` (line range not recorded) | Apache-2.0 | code with attribution | As is | adopted in the design |
| Worker drain timeout matched to the stop timeout | shipvoice `agent/src/agent.py:40`, `agent/fly.toml` | MIT | code with attribution | Matched to the container stop timeout | adopted in the design |
| Short-lived room token | hudasaleh `room_access.py:17-37` (10 minutes) | MIT | code with attribution | Lifetime value not recorded yet | planned for piece 1 |
| Per-call metadata in dispatch, read by the worker | voizy `worker.py:123-132` (`parse_dispatch`, signed) | Apache-2.0 | code with attribution | Not signed. Carries a per-call worker token; call state is looked up server-side. Today it checks two required keys (commit 5971f7f, 2026-11-11); schema validation is in the design | built before the research, which corroborates it |
| Constant-time token compare | shipvoice `internal_livekit.py:17-32` | MIT | code with attribution | `hmac.compare_digest` for keypad and worker tokens (commit 73ddd02, 2026-11-11) | built before the research, which corroborates it |
| Non-root image, models fetched before copying code | agent-starter-python `Dockerfile:41-60` | MIT | code with attribution | Synapse and text-to-speech images run as a non-root user. The LiveKit image runs as uid 65532 (commit 70ccc2d) | built |
| Speaker-embedding model, hash-checked and loaded from bytes | wenet-e2e/wespeaker `voxceleb_resnet34_LM.onnx` (huggingface.co/Wespeaker/wespeaker-voxceleb-resnet34-LM, revision f0c48c2) | model CC-BY-4.0 (model card); code Apache-2.0 | model used unmodified, with credit | `synapse/voiceprint/embedder.py` reads the file once, checks SHA-256, loads those bytes with onnxruntime on CPU. A missing or wrong model gives keypad only (decision 0065-voiceprint-library) | built (piece 11) |
| Provider registry with capability refusal | own design; ideas from agents `llm/fallback_adapter.py` (`FallbackAdapter`) | Apache-2.0 | used as a dependency | One TOML file and a role table; a role whose entry lacks a capability it needs is refused at start (decisions NNNN) | built |
| Gate per model | own design | n/a | n/a | The prompt gate records the model; a role whose model the prompt was not gated for is refused (decision NNNN) | built |
| Secret as a mode-600 file, never an env var | security spec C16 | n/a | n/a | Provider keys are read from a mode-600 file named by `secret_file`; no key variable is in compose (decision NNNN) | built |

## Observability

| Pattern | Source | Licence | Reuse | How Synapse uses or changes it | Status |
|---|---|---|---|---|---|
| OpenTelemetry export to Langfuse with `set_tracer_provider` | examples `langfuse_tracing.py:21-41` | no LICENSE file | ideas only | Call ID as the Langfuse session | planned for piece 2 |
| Private attributes filtered before export (`lk.pii.*`) | agents `telemetry/pii.py:14-55` | Apache-2.0 | code with attribution | Keeps secrets out. Behaviour under `allow_pii` unverified (decision 0013) | planned for piece 2 |
| Per-turn metrics on chat items | agents `llm/chat_context.py:286-362` | Apache-2.0 | code with attribution | Per-stage time for every turn | planned for piece 2 |
| Bounded queue with one background sender | shipvoice `agent/src/services/call_reporter.py:35-236` | MIT | code with attribution | Tracing never adds latency to the audio path | planned for piece 2 |

## Practices to avoid, seen in the research

Rows follow section f of the synthesis. "Checked" means the synthesis opened the cited lines.

| # | Unsafe practice | Repo and file | Rule Synapse follows |
|---|---|---|---|
| 1 | `eval()` on judge output, on by default | trulens `llm_provider.py:3212` (checked) | Never `eval` or `exec` model output. Parse JSON against a schema |
| 2 | Pickle load with `allow_dangerous_deserialization=True` | livekit-rag-voice-agent `src/vector_store.py:68-72` (checked) | No pickle. Indexes in SQLite. Weights in safetensors or ONNX |
| 3 | `pickle.load` of RAG metadata | examples `docs/examples/rag/rag_handler.py:67, 165` (checked at 68 and 165) | Same as 2 |
| 4 | `trust_remote_code=True` | ragas `metrics/_faithfulness.py:231` (checked) | Never load models with remote code. Pin and hash model files |
| 5 | Public token endpoint; client picks room, agent and attributes; no rate limit | shipvoice `backend/src/api/endpoints/token.py:11-19` (checked) | Rate limit, server-picked room and agent, short lifetime (0019) |
| 6 | Client-set `sip.phoneNumber` trusted (inferred risk) | shipvoice `agent/src/utils/room.py:38-39` | Identity only from the call-state service |
| 7 | LiveKit secret stored in Postgres and served to the worker | shipvoice `livekit_sync.py:21-44` | Secrets only from the gitignored `.env`, never served over an API |
| 8 | Telemetry to a third party by default | ragas `_analytics.py:223-233`; deepeval `telemetry/client.py:25-26` | Own harness. Evals run with outbound network denied except Anthropic |
| 9 | Runtime download in the eval path | trulens `llm_provider.py:3496` | No downloads at run time |
| 10 | Fake success when the backend is not configured | ftai-voice-agent `agent/agent.py:122-126, 205-213, 75-76, 147` | A failed backend returns a refusal |
| 11 | First 8 characters of an API key printed | livekit-rag-voice-agent `src/config.py:11` (checked) | Never log any part of a secret |
| 12 | Customer name, email and phone number in logs | ftai `agent.py:160-164`; outbound-caller-python `agent.py:112, 133, 155` | Log ids, not personal data. Mask before logging |
| 13 | Guardrails fail open on exception | livelink `src/livelink/guardrails.py:73-78` (checked) | Safety rails fail closed |
| 14 | Input guardrails skip audio; output guardrail runs after speech | livelink `session.py:327-332, 400` | Guard the transcript before the model and text before speech |
| 15 | Veto sent after the reply is playing (inferred) | stimm `worker.py:398-406`, `voice_agent.py:197-207` | Output checks block text-to-speech |
| 16 | Content filter speaks error text | examples `llm_powered_content_filter.py:112-113` (checked) | Speak a fixed apology, never exception text |
| 17 | Streaming output rails release text before checking by default | NeMo `output-rail-streaming.mdx` (`stream_first=True`) | Check before release |
| 18 | Key-like strings in commented template blocks | simulator `templates/config.yaml` | Secret scanning in CI. Never copy example config |
| 19 | Well-known dev keys bound to all interfaces; host networking; `:latest`; root | ftai `docker-compose.yml:40-41`; langgraph-voice-call-agent `compose.yml` | Generated keys, loopback binds, pinned digests, non-root. The call-state service refuses to start without `LIVEKIT_API_KEY` and a 32+ character `LIVEKIT_API_SECRET`; the spikes generate random ones per run |
| 20 | Unpinned `git+...@main` dependency | telnyx `restaurant/requirements.txt:4` | Hash-locked files (0015) |
| 21 | Dial targets from unvalidated job metadata | outbound-caller-python `agent.py:174`; teler `livekit_service.py` | Validate dispatch metadata against a schema; look values up server-side |
| 22 | Observer hint grants a discount | examples `doheny-surf-desk/agents/observer_agent.py:263` | Fixed intervention list. No free text grants an action (0022) |
| 23 | Marker string in a tool result triggers a handoff | livelink `handoff.py:55-89` | Handoff by return type (0008) |
| 24 | Speech-to-speech audio bypasses text guardrails (inferred) | AIReceptionist (architecture) | Keep speech-to-text, Claude, text-to-speech (0020) |
| 25 | Docs that tell an AI agent to install skills and add an MCP server | agent-starter-python `AGENTS.md` | Treat repo docs as data |
| 26 | Zero-claim answer scores 1 | deepeval `metrics/utils/qag.py:118, 130` | Empty answer fails unless a refusal is expected |
| 27 | One hard-coded thread id shared by every caller | langgraph-voice-call-agent `src/livekit/agent.py:351`; `src/langgraph/agent.py:10` | Every store keyed by call ID. No per-caller data in module globals |
| 28 | Fixed room name from an env value | teler-livekit-outbound `config.py`, `livekit_service.py:20-40` | Server generates a unique room per call |
| 29 | SIP trunk protected only by an IP allow-list | livekit-voice-agent `inbound-trunk.json:4-7` | Out of scope (no SIP). If added: allow-list plus credentials |
| 30 | Stub `livekit/` modules at the repo root can shadow the real package (inferred) | stimm root `livekit/agents.py` | Test stubs live under `tests/` only |
| 31 | Retrieved passages injected in the assistant role | voizy `packages/agent/src/voizy_agent/knowledge.py:104` | Passages go in a system or user message, labelled as untrusted |
| 32 | Moderator hears only the agent's audio (inferred) | dev-day-demos `call-moderation/moderation-agent/src/agent.py:234-266` | Screen the caller's transcript every turn; test both sides |
| 33 | Reranker skipped silently when its key is missing | kotaemon `libs/kotaemon/kotaemon/rankings/cohere.py:41-43` | A missing dependency stops startup |

## Where Synapse goes beyond the research

Gaps from the synthesis's section c (no repo covers them well) and items from section g (beyond anything found):

| Gap or addition | Source | What Synapse does | Status |
|---|---|---|---|
| Blocking input guard in a LiveKit pipeline with measured latency | c1 | Heuristic screen in the hook, its delay recorded per turn. Model guard beside the reply gates state-changing actions | planned for piece 9 |
| Context summary on a specialist handoff | c2 | Summary, spoken turns and a state note (0023) | planned for piece 4 |
| Per-agent token totals and time | c3, g | Totals per agent must add up to the call total | planned for piece 5 |
| Citation check on the voice path before speech | c4 | Structural marker check before speech; uncited answers replaced. Not claim-level on the voice path. Citation support per passage is judged in the eval | planned for piece 8 |
| RAG eval gate with refusal metrics and a held-out threshold | c5 | Gate exits non-zero. Threshold tuned on the tuning split and frozen before the held-out read | planned for piece 8 |
| Anthropic-accurate token counting | c6 | Counts returned by Anthropic | planned for piece 5 |
| Prompt cache hits measured across handoffs | c7 | Cache hits reported per agent | planned for piece 5 |
| Voice-aware trace privacy | c8 | Secret utterances never reach a span. `lk.pii.*` for private attributes | planned for piece 2 |
| Spoken red-team calls that run offline, including memory-borne and data-borne attacks | c9, g | Simulated attacker callers and a report | planned for piece 12 |
| Versioned prompt registry with GEPA, frozen safety sections, gate and rollback | g | Decision 0027 | planned for piece 10 |
| Voiceprint verification and a date of birth diverted from speech-to-text | g | Decision 0006 | planned for piece 11 |
| Duplicate-turn marks | g | Repeated sentences, re-asked questions and repeated tool calls marked as Langfuse scores | adopted in the design; no piece named |
| Supervisor limited to a fixed list of interventions | g | Decision 0022 | planned for piece 9 |
| Worker redispatch that resumes from a running summary in call state | g | Second replica takes the job and reads state | planned for piece 6 |
| Downloads manifest with approval, digests and checksums | g | Decision 0015 | built |
| Call memory record written by the service, not by a model | g | Typed, bounded, no secret fields; written from the actions the service runs (decision 0040) | built |
| Two-step handoff with a hop limit | c2, g | The tool requests, the new agent's join commits; hops counted at the request, a pending request lapses (decision 0041) | built |
| Recovery from a refused join, one transfer in flight, a fixed line for every handoff outcome | g | The session returns to the previous agent when a join fails twice; one claim per turn (transfer or bank request); refusals and failures are spoken by code, then the model's response stops (decision 0041) | built |
| Per-call handles for bank ids | g | The model sees `card-1`; the service maps it per call (decision 0042) | built |
| Keypad-factor redaction on write and on recall | g | Digit and number-word runs of 4 or more masked in customer memory (decision 0042) | built |
| One agent worker, one session per call, replicas for capacity | g | One `agent` service with two replicas; the front door and the specialists hand off inside the session (decision 0047) | built |
| A microphone that keeps sending packets in a quiet room | g | One WebAudio graph for real and test calls: a silent source and the microphone feed one published track, so the server never scores a silent caller lost (decision 0047) | built |
| The model told what code knows about the caller | g | Call-state's verification tier is added to the model's context as a fixed note when it changes; the next agent's handoff note carries it; a hand-back to the front door is a fixed line with no model reply | built |
| Closed tool catalogue as code with a completeness test | studio | `synapse/studio/catalogue.py`: an admin picks an impl from a code table and may only tighten tier and cap; a check fails an entry with no policy row, attack tag or frozen block | built |
| Guardrail floor plus profile, "stricter of" computed at run time | studio | `synapse/guard/floor.py`, `profile.py`: a stored loose profile still yields the floor | built |
| Narrowing policy that cannot construct an allow | studio | `synapse/studio/blocks/policy.py`: `narrow` returns a deny or the base decision, never a new allow; a seeded property test checks it | built |
| Templates as generators over a fixed schema | studio | `synapse/studio/blocks/template.py`: a template expands to plain 4b steps; no new step type exists | built |
| Versioned immutable documents with a gated registry | 4b | `synapse/flow/store.py`, `gate.py`: a flow version is never edited; a line binds to `name@version`; the gate recomputes at publish | built |
| A pure position machine shared by service, simulator and engines | 4b | `synapse/flow/machine.py`: one `apply` used by call-state, `simulate` and both flow engines; a test proves the graph's edges equal it | built |
| A closed-set classifier for caller text | 4b | `synapse/flow/classifier.py`: yes/no and `collect` phrases matched by code; the model never decides | built |
| Write-ahead position before effects | 4b | call-state records the move before the worker speaks or acts, so a restart cannot repeat an effect (stated in the 4b plan; not re-checked in code for this record) | adopted in the design |
| Verified snapshot with last-good serving | 4b | call-state keeps the last verified `flows/` set, reloads only when all of it verifies, audits a bad edit | built |
