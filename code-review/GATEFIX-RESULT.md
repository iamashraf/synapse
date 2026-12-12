# Gate fix r3

1. test_line_by_names_only_users_the_viewer_may_see: stale pin. Line `by` is the staff id now; a viewer who may not see a superuser gets the stored id (`_namer` + `sees`, flows_api.py), never the name. Production correct. Pin is now `zed.staff_id`.
2. test_resume_by_header_and_by_query_and_nothing_replays_without_an_id: real race. The stream was ended by a 0.4 s timer; under load the session was destroyed before the stream's first pass yielded the replay (`/api/events` rechecks the session before draining). Fix: `first_pass_done()` in tests/test_console_events.py ends the stream when its second pass starts, so the first pass has sent everything.
3. test_an_agent_stream_ends_when_call_state_cannot_confirm_access: real race. A 0.2 s timer set `fail_get` before the stream had opened, so the snapshot read failed and no frame came (IndexError). Fix: break call-state only after the first pass. No production bug: no `set_model` call seen, the failure was an empty stream.
Also: test_headers_retry_first_and_pings counted pings in a 0.45 s window (same family); it now ends after 20 idle passes (at least 1 s). `sse()` cancels its timer when the stream ends itself.

Second full run (after the above) showed two other flakes, both outside the first three:
4. test_a_failed_graph_run_is_told_apart_from_a_mismatch: real race. `audit_rows` writes on the audit thread after it returns; the test read the JSONL at once. Fix: the `graph_trail` rows() waits for the single audit thread's queue (`audit_pool().submit(lambda: None).result()`).
5. test_a_request_refused_for_its_size_is_compacted_and_answered_once: wall-clock bound. The compactor reads the call record from call-state against the production RECORD_WAIT (1.5 s); at 18 shards the read timed out ("compaction could not read the record: TimeoutError"). Marked `load_sensitive`, run in the load tier. Not reproducible with 24 busy loops.
