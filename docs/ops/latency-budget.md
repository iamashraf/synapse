# Latency budget

Every setting that adds or bounds time between the caller's last word and the answer, with its intended value and why.
The source is `synapse/workers/latency_budget.py`. `tests/test_latency_budget.py` fails when a default in the code, the compose file or the LiveKit library differs from this table.

To change a value: change the code or compose default, then its row in `latency_budget.py` (value and reason), then the row here.

Values are seconds unless the name says otherwise.

## Worker code

Read from the worker modules by `latency_budget.current()`.

| Setting | Value | Reason |
|---|---|---|
| `turn_detector` | `v1-mini` | LiveKit's local audio turn detector decides the end of turn; no cloud call |
| `endpoint_min` | `0.3` | LiveKit's own default with a streaming turn detector; under 0.45 the VAD end comes later anyway |
| `endpoint_max` | `2.5` | the only guard for a caller who pauses mid-sentence; lowering it is an owner decision |
| `endpointing_mode` | `fixed` | dynamic mode only raises the floor and keeps the ceiling |
| `preemptive_generation` | `False` | an early reply would send the raw transcript to the model before the guard masks it |
| `vad_min_silence` | `0.4` | 0.30 splits numbers read with a pause; lowering it is an owner A/B |
| `vad_prefix_padding` | `0.5` | backdates the start of speech, adds no wait |
| `early_stt_margin` | `0.2` | the early request waits as long as the turn detector does |
| `interruption_min_duration` | `0.25` | half the library default, so a caller cuts in sooner |
| `digit_pace` | `False` | wider endpointing for read digits is off unless a flow asks for it |
| `digit_min` | `1.2` | only while digit pace is armed: a caller reading a number pauses between groups |
| `digit_max` | `4.0` | only while digit pace is armed |
| `confirm_min_delay` | `1.0` | a bank action: a short pause before 'but not that one' must not commit a lone yes |
| `confirm_max_delay` | `1.5` | the ceiling for a yes or no answer, below the normal one |
| `record_wait` | `1.5` | a cap, not a wait: past it the turn goes on without the verification note |
| `llm_attempt_timeout` | `8.0` | one model attempt; the first token deadline speaks before it |
| `llm_max_retry` | `1` | one retry, sent 0.1 s after the failure by the library |
| `first_token_deadline` | `4.5` | the caller hears a fixed line when the model is this late; it adds no wait |
| `handoff_first_token_deadline` | `6.0` | a new agent's first request writes the prompt cache |
| `warm_at_handoff` | `False` | one 1-token request at a hand-off writes the new agent's prompt cache (about 2k tokens); off until a live A/B |
| `warm_timeout` | `5.0` | a cap on that background request; no reply waits for it |
| `speech_conn_timeout` | `3.0` | a cap on one speech request; Whisper answers in 0.7 s at the 90th percentile |
| `speech_max_retry` | `1` | one retry, sent 0.1 s after the failure by the library |
| `min_clause_chars` | `20` | a shorter head leaves an audible gap before the rest of its sentence |
| `clause_lookahead` | `40` | about 35 ms of model text, enough to see a transfer announcement before its head is spoken |
| `max_hold_chars` | `400` | a sentence with no end is released here; masking still sees whole numbers |
| `first_chunk_default` | `40` | the code default; compose ships the same |
| `tts_speed` | `1.0` | fixed lines are cached at this speed only |
| `aec_warmup` | `0.5` | the library default is 3.0; barge-in works sooner after the agent starts speaking |
| `filler_delay` | `0.6` | idle time before a tool's waiting line; a healthy bank call answers sooner |
| `knowledge_ack` | `False` | off: the rotating filler; SPEECH_KNOWLEDGE_ACK=1 gives a knowledge search one short ack in place of it |
| `ack_delay` | `0.8` | idle time after a knowledge search starts before its one short ack; SPEECH_KNOWLEDGE_ACK=1 sets the ack |
| `filler_interval` | `3.4` | the second waiting line, after the first has played |
| `filler_worth_s` | `1.5` | a knowledge answer gets a waiting line only after a reply this slow, and only if none has played yet |
| `knowledge_placement` | `prefetch` | the search starts on the final transcript and the hook waits for it: the model's first request has the passages |
| `knowledge_timeout` | `6.5` | a cap on one search; reaches the grounding provider's timeout_s of 5.0, as compose does |
| `knowledge_retry_after` | `0.2` | one retry, on a connect error only |
| `prefetch_budget` | `7.0` | a cap on both searches together; past it the caller hears the fixed line |
| `handoff_presearch` | `False` | off until the live A/B; on starts the target's search at the transfer, so its ground time overlaps the hand-off |
| `playout_wait` | `30.0` | a cap on the old agent's own speech before the hand-off is asked |
| `status_wait` | `3.0` | a cap on a card lookup |
| `check_wait` | `3.0` | a cap on a voice or date check; past it the step fails closed |
| `task_poll` | `0.1` | after a read-back, when the flow moved to another agent meanwhile |
| `spoken_wait` | `1.0` | a cap on waiting for a reply's report before a flow event |
| `num_idle_processes` | `1` | one warm process per replica; a second one does not fit the replica's memory |
| `load_threshold` | `0.7` | the library's production default |
| `away_timeout` | `15.0` | silence before 'Are you still there?'; not on the turn path |
| `partial_interval` | `0.5` | live view only, never awaited by a reply; 0.25 sent every played word, each a locked write in call-state |

## Compose environment of the agent

The default after `:-` in `deploy/compose.yaml`. `not set` means compose must not pass the name.

| Setting | Value | Reason |
|---|---|---|
| `SPEECH_VAD_SILENCE` | `0.40` | as vad_min_silence |
| `SPEECH_EARLY_STT` | empty | off until the live A/B; on saves about 0.17 s on a turn below the ceiling |
| `SPEECH_ENDPOINTING` | `fixed` | as endpointing_mode |
| `SPEECH_ENDPOINT_MIN` | `0.3` | as endpoint_min |
| `SPEECH_ENDPOINT_MAX` | `2.5` | as endpoint_max |
| `SPEECH_DIGIT_PACE` | `0` | as digit_pace |
| `SPEECH_FILLER_DELAY` | `0.6` | as filler_delay |
| `SPEECH_KNOWLEDGE_ACK` | `0` | as knowledge_ack |
| `SPEECH_ACK_DELAY` | `0.8` | as ack_delay |
| `SPEECH_STREAM_TTS` | empty | off: Kokoro returns one batch per sentence, so streaming gains nothing |
| `SPEECH_MIN_SENTENCE_LEN` | empty | the library's sentence splitter default |
| `SPEECH_FIRST_CHUNK_CHARS` | `40` | TTS waits for the whole first chunk: 0.15 s at 30-45 chars, 0.6 s at 60-75; 0 is off |
| `KNOWLEDGE_TIMEOUT_S` | `6.5` | the same as the code default, knowledge_timeout |
| `HANDOFF_PRESEARCH` | `0` | as handoff_presearch |
| `KNOWLEDGE_PLACEMENT` | not set | not set: the code default (prefetch) applies |
| `LLM_ATTEMPT_TIMEOUT` | not set | not set: the code default applies |
| `FIRST_TOKEN_DEADLINE` | not set | not set: the code default applies |
| `WARM_AT_HANDOFF` | `0` | as warm_at_handoff |

## Compose CPU limits

A throttled container adds wait to every turn.

| Setting | Value | Reason |
|---|---|---|
| `agent` | `${AGENT_CPUS:-2.0}` | at 0.5 the VAD ran up to 27 s behind real time |
| `callstate` | `2` | at 0.5 every turn hook waited on a throttled record read |

## LiveKit library defaults relied on

Values of livekit-agents the worker uses without setting them. A library upgrade that moves one fails the test.

| Setting | Value | Reason |
|---|---|---|
| `streaming_endpointing_min` | `0.3` | the worker's endpoint_min is the library's own value |
| `streaming_endpointing_max` | `2.5` | the worker's endpoint_max is the library's own value |
| `eot_min_silence_ms` | `200` | the turn detector is asked after this much silence |
| `eot_unlikely_threshold_en` | `0.36` | below it the turn waits endpoint_max |
| `false_interruption_timeout` | `2.0` | silence before a paused reply resumes after a noise; shortening it is an owner A/B |
| `resume_false_interruption` | `True` | a noise pauses the reply and does not drop it |
| `min_consecutive_speech_delay` | `0.0` | no gap is added between two agent lines |
| `first_retry_interval` | `0.1` | the one retry of a failed request goes out at once |
| `vad_min_silence_default` | `0.55` | the worker sets 0.40 |

## Behaviour changes on deploy

- The Documents page shows a read-only Knowledge providers table on the shipped config. The OKF v2 upload option appears only when a configured provider requires `okf_nav` and advertises it.
- `SPEECH_KNOWLEDGE_ACK` is off by default: a knowledge search keeps the rotating filler. Set it to 1 only for the live retest: one short ack ("Let me check.") at `SPEECH_ACK_DELAY` then replaces the filler. Compare first-answer audio before and after from the `first_audio_s` and `filler_silence` stage fields.
- With the ack off, three things differ from the previous release, each a fix: the rotating filler counts its delay from the start of an early search (one begun before the turn hook), not from the hook, so it is no longer later than `SPEECH_FILLER_DELAY` after the search began; a question that gets the advice disclosure gets no filler line behind it, as the disclosure is already speech; and the reply-wait line is skipped once a filler has played, which is more often the case now that the filler can fire at once for an early search.
- A follow-up's second search is sent only when at least `MIN_SEARCH_S` (1.5 s) of the prefetch budget is left. Under that a provider has no useful time, so the none already held is used.
- A tool search (the model's own search_knowledge call) is now sent what is left of the turn's search budget, and none under `MIN_SEARCH_S` is sent. A follow-up's topic search keeps `MIN_SEARCH_S` back for the plain search, so it takes at most 5.5 s of the 7.0 s budget (it took 6.5 s before, which left the plain search no time). A tool search made after a slow prefetch therefore gets less time than before.
- A `/search` whose client closes the connection is cancelled at once: the provider request ends and its slot frees, logged as `status=client_gone`. The worker marks a search begun before the turn needs it (transcript, commit, hand-off) `speculative`, and the service refuses it as busy when the provider's slot is taken; the turn then makes its own search, which queues as before. Deploy `knowledge` before the agent: an old knowledge service refuses the new field with 422.
- `busy_wait` is on by default: each wait logs an INFO line and counts once under the metric label `wait_outcome`. The collector yaml has the new label, so restart the collector.
- The worker always sends `speculative: true` on transcript, commit and hand-off searches. An old knowledge service answers 422, so deploy knowledge before the agent.
- A tool search sends `budget_ms` and is not sent under 1.5 s left (`MIN_SEARCH_S`).
- The span attribute `synapse.knowledge.wait_ms` is always set.
- A client disconnect cancels the search, logs `status=client_gone` and returns 499.
- Any client-side cancel earlier than `budget_ms` minus `CALLER_GONE_MARGIN_S` frees a breaker probe, including the prefetch cancel of an early task (intended).
- The transcript, the answer record and the trace mask with the call's pinned policy words, plus the default's: a policy cannot drop a default cue or id word.
- The seed `front_door` prompt and its routing cases changed.
- Langfuse export masks caller identity by default (`SYNAPSE_TRACE_MASK_IDENTITY=1`): names, phones, emails, postcodes, dates of birth and addresses read `[name]`, `[phone]`, `[email]`, `[postcode]`, `[dob]`, `[address]`, and an email or phone that read `[withheld]` now reads its own token.

## Deploy note

The knowledge service's `/search` body refuses unknown fields. A new worker sends `budget_ms` and `past`, so an old knowledge service answers every search with 422. Restart or redeploy `knowledge` before the agent, or together with it.
- A decline line is now worded by cause: "That is taking longer than I expected." for a deadline, timeout or busy decline, "I can't reach that information right now." otherwise. Chat uses the same two lines on purpose (they say nothing voice-specific), and `service_alerts` counts both as the knowledge-down signal.

## Swap guard for a live window

A live window stops when the host swap in use (`sysctl vm.swapusage`, the used figure) reaches 19.5 GB (19968 MB), or when the page-out count has risen by 2000 since the window began. Read `vm_stat` for the Pageouts figure and record it once at the start of the window. Check both figures before each step and between call batches, not only at the start. A stop ends the step, starts no recreate, and goes to the coordinator.
