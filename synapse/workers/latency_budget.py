"""The latency budget: every setting that adds or bounds wall-clock time between the caller's last word and the answer,
with its intended value and the one-line reason for it. Nothing at run time reads this module. tests/test_latency_budget.py
compares each entry with the code, the compose file and the installed LiveKit library, and with the table in
docs/ops/latency-budget.md, so a default cannot change without the reason beside it being read and updated."""

# name -> (value, reason). CODE names are read by current(); the others by the test.
CODE: dict[str, tuple[object, str]] = {
    # the end of the caller's turn
    "turn_detector": ("v1-mini", "LiveKit's local audio turn detector decides the end of turn; no cloud call"),
    "endpoint_min": (0.3, "LiveKit's own default with a streaming turn detector; under 0.45 the VAD end comes later anyway"),
    "endpoint_max": (2.5, "the only guard for a caller who pauses mid-sentence; lowering it is an owner decision"),
    "endpointing_mode": ("fixed", "dynamic mode only raises the floor and keeps the ceiling"),
    "preemptive_generation": (False, "an early reply would send the raw transcript to the model before the guard masks it"),
    "vad_min_silence": (0.40, "0.30 splits numbers read with a pause; lowering it is an owner A/B"),
    "vad_prefix_padding": (0.5, "backdates the start of speech, adds no wait"),
    "early_stt_margin": (0.2, "the early request waits as long as the turn detector does"),
    "interruption_min_duration": (0.25, "half the library default, so a caller cuts in sooner"),
    "digit_pace": (False, "wider endpointing for read digits is off unless a flow asks for it"),
    "digit_min": (1.2, "only while digit pace is armed: a caller reading a number pauses between groups"),
    "digit_max": (4.0, "only while digit pace is armed"),
    "confirm_min_delay": (1.0, "a bank action: a short pause before 'but not that one' must not commit a lone yes"),
    "confirm_max_delay": (1.5, "the ceiling for a yes or no answer, below the normal one"),
    # the turn hook and the model
    "record_wait": (1.5, "a cap, not a wait: past it the turn goes on without the verification note"),
    "llm_attempt_timeout": (8.0, "one model attempt; the first token deadline speaks before it"),
    "llm_max_retry": (1, "one retry, sent 0.1 s after the failure by the library"),
    "first_token_deadline": (4.5, "the caller hears a fixed line when the model is this late; it adds no wait"),
    "handoff_first_token_deadline": (6.0, "a new agent's first request writes the prompt cache"),
    "warm_at_handoff": (False, "one 1-token request at a hand-off writes the new agent's prompt cache (about 2k tokens); off until a live A/B"),
    "warm_timeout": (5.0, "a cap on that background request; no reply waits for it"),
    "speech_conn_timeout": (3.0, "a cap on one speech request; Whisper answers in 0.7 s at the 90th percentile"),
    "speech_max_retry": (1, "one retry, sent 0.1 s after the failure by the library"),
    # what is held before the caller hears it
    "min_clause_chars": (20, "a shorter head leaves an audible gap before the rest of its sentence"),
    "clause_lookahead": (40, "about 35 ms of model text, enough to see a transfer announcement before its head is spoken"),
    "max_hold_chars": (400, "a sentence with no end is released here; masking still sees whole numbers"),
    "first_chunk_default": (40, "the code default; compose ships the same"),
    "tts_speed": (1.0, "fixed lines are cached at this speed only"),
    "aec_warmup": (0.5, "the library default is 3.0; barge-in works sooner after the agent starts speaking"),
    # fillers
    "filler_delay": (0.6, "idle time before a tool's waiting line; a healthy bank call answers sooner"),
    "knowledge_ack": (True, "a knowledge search gets one short ack in place of the rotating filler; SPEECH_KNOWLEDGE_ACK=0 brings the filler back"),
    "ack_delay": (0.8, "idle time after a knowledge search starts before its one short ack; SPEECH_KNOWLEDGE_ACK=0 restores the filler"),
    "filler_interval": (3.4, "the second waiting line, after the first has played"),
    "filler_worth_s": (1.5, "a knowledge answer gets a waiting line only after a reply this slow, and only if none has played yet"),
    # knowledge
    "knowledge_placement": ("prefetch", "the search starts on the final transcript and the hook waits for it: the model's first request has the passages"),
    "knowledge_timeout": (6.5, "a cap on one search; reaches the grounding provider's timeout_s of 5.0, as compose does"),
    "knowledge_retry_after": (0.2, "one retry, on a connect error only"),
    "prefetch_budget": (7.0, "a cap on both searches together; past it the caller hears the fixed line"),
    # hand-off
    "handoff_presearch": (False, "off until the live A/B; on starts the target's search at the transfer, so its ground time overlaps the hand-off"),
    "playout_wait": (30.0, "a cap on the old agent's own speech before the hand-off is asked"),
    "status_wait": (3.0, "a cap on a card lookup"),
    "check_wait": (3.0, "a cap on a voice or date check; past it the step fails closed"),
    "task_poll": (0.1, "after a read-back, when the flow moved to another agent meanwhile"),
    "spoken_wait": (1.0, "a cap on waiting for a reply's report before a flow event"),
    # the job
    "num_idle_processes": (1, "one warm process per replica; a second one does not fit the replica's memory"),
    "load_threshold": (0.7, "the library's production default"),
    "away_timeout": (15.0, "silence before 'Are you still there?'; not on the turn path"),
    "partial_interval": (0.5, "live view only, never awaited by a reply; 0.25 sent every played word, each a locked write in call-state"),
}

# The agent service's environment in deploy/compose.yaml: name -> (default after ':-', reason).
COMPOSE_ENV: dict[str, tuple[str, str]] = {
    "SPEECH_VAD_SILENCE": ("0.40", "as vad_min_silence"),
    "SPEECH_EARLY_STT": ("", "off until the live A/B; on saves about 0.17 s on a turn below the ceiling"),
    "SPEECH_ENDPOINTING": ("fixed", "as endpointing_mode"),
    "SPEECH_ENDPOINT_MIN": ("0.3", "as endpoint_min"),
    "SPEECH_ENDPOINT_MAX": ("2.5", "as endpoint_max"),
    "SPEECH_DIGIT_PACE": ("0", "as digit_pace"),
    "SPEECH_FILLER_DELAY": ("0.6", "as filler_delay"),
    "SPEECH_KNOWLEDGE_ACK": ("1", "as knowledge_ack"),
    "SPEECH_ACK_DELAY": ("0.8", "as ack_delay"),
    "SPEECH_STREAM_TTS": ("", "off: Kokoro returns one batch per sentence, so streaming gains nothing"),
    "SPEECH_MIN_SENTENCE_LEN": ("", "the library's sentence splitter default"),
    "SPEECH_FIRST_CHUNK_CHARS": ("40", "TTS waits for the whole first chunk: 0.15 s at 30-45 chars, 0.6 s at 60-75; 0 is off"),
    "KNOWLEDGE_TIMEOUT_S": ("6.5", "the same as the code default, knowledge_timeout"),
    "HANDOFF_PRESEARCH": ("0", "as handoff_presearch"),
    "KNOWLEDGE_PLACEMENT": (None, "not set: the code default (prefetch) applies"),
    "LLM_ATTEMPT_TIMEOUT": (None, "not set: the code default applies"),
    "FIRST_TOKEN_DEADLINE": (None, "not set: the code default applies"),
    "WARM_AT_HANDOFF": ("0", "as warm_at_handoff"),
}

# CPU limits in deploy/compose.yaml: service -> (cpus, reason).
COMPOSE_CPUS: dict[str, tuple[str, str]] = {
    "agent": ("${AGENT_CPUS:-2.0}", "at 0.5 the VAD ran up to 27 s behind real time"),
    "callstate": ("2", "at 0.5 every turn hook waited on a throttled record read"),
}

# Defaults of the installed LiveKit library that the worker relies on and does not set: name -> (value, reason).
LIBRARY: dict[str, tuple[object, str]] = {
    "streaming_endpointing_min": (0.3, "the worker's endpoint_min is the library's own value"),
    "streaming_endpointing_max": (2.5, "the worker's endpoint_max is the library's own value"),
    "eot_min_silence_ms": (200, "the turn detector is asked after this much silence"),
    "eot_unlikely_threshold_en": (0.36, "below it the turn waits endpoint_max"),
    "false_interruption_timeout": (2.0, "silence before a paused reply resumes after a noise; shortening it is an owner A/B"),
    "resume_false_interruption": (True, "a noise pauses the reply and does not drop it"),
    "min_consecutive_speech_delay": (0.0, "no gap is added between two agent lines"),
    "first_retry_interval": (0.1, "the one retry of a failed request goes out at once"),
    "vad_min_silence_default": (0.55, "the worker sets 0.40"),
}


def current() -> dict[str, object]:
    """The value of each CODE entry as the code has it now. Imports the worker: call it from a test, not at run time."""
    from synapse.workers import agent, base, common, confirm, early_stt, fixed_audio, flow_direct, flow_steps, handoff_presearch, knowledge, knowledge_client, knowledge_search, lines, live_transcript, output, pace, prefix_warm, verify
    from synapse.workers.tools import lookup
    s, turn = pace.Settings(), agent.turn_handling()
    return {
        "turn_detector": turn["turn_detection"].model.removeprefix("turn-detector-"),
        "endpoint_min": s.endpoint_min, "endpoint_max": s.endpoint_max, "endpointing_mode": s.endpointing,
        "preemptive_generation": turn["preemptive_generation"]["enabled"],
        "vad_min_silence": common.VAD_MIN_SILENCE, "vad_prefix_padding": common.VAD_PREFIX_PADDING,
        "early_stt_margin": early_stt.MARGIN, "interruption_min_duration": turn["interruption"]["min_duration"],
        "digit_pace": s.digit_pace, "digit_min": s.digit_min, "digit_max": s.digit_max,
        "confirm_min_delay": confirm.ANSWER_MIN_DELAY, "confirm_max_delay": confirm.ANSWER_MAX_DELAY,
        "record_wait": base.RECORD_WAIT, "llm_attempt_timeout": agent.LLM_CONN.timeout, "llm_max_retry": agent.LLM_CONN.max_retry,
        "first_token_deadline": base.FIRST_TOKEN_DEADLINE, "handoff_first_token_deadline": base.HANDOFF_FIRST_TOKEN_DEADLINE,
        "warm_at_handoff": prefix_warm.WARM_AT_HANDOFF, "warm_timeout": prefix_warm.WARM_TIMEOUT_S,
        "speech_conn_timeout": agent.SPEECH_CONN.timeout, "speech_max_retry": agent.SPEECH_CONN.max_retry,
        "min_clause_chars": output.MIN_CLAUSE_CHARS, "clause_lookahead": output.CLAUSE_LOOKAHEAD, "max_hold_chars": output.MAX_HOLD_CHARS,
        "first_chunk_default": fixed_audio.FIRST_CHUNK_DEFAULT, "tts_speed": fixed_audio.SPEED, "aec_warmup": agent.AEC_WARMUP,
        "filler_delay": s.filler_delay, "knowledge_ack": s.knowledge_ack, "ack_delay": s.ack_delay, "filler_interval": lines.FILLER_INTERVAL, "filler_worth_s": knowledge.FILLER_WORTH_S,
        "knowledge_placement": knowledge.PLACEMENT, "knowledge_timeout": knowledge_client.TIMEOUT,
        "knowledge_retry_after": knowledge_client.RETRY_AFTER, "prefetch_budget": knowledge_search.PREFETCH_BUDGET,
        "handoff_presearch": handoff_presearch.enabled(), "playout_wait": base.PLAYOUT_WAIT, "status_wait": lookup.STATUS_WAIT, "check_wait": verify.CHECK_WAIT,
        "task_poll": flow_steps.TASK_POLL, "spoken_wait": flow_direct.SPOKEN_WAIT,
        "num_idle_processes": agent.server._num_idle_processes, "load_threshold": agent.server._load_threshold,
        "away_timeout": s.away_timeout, "partial_interval": live_transcript.INTERVAL,
    }
