
## Waterfall
Commit: abc1234. Provider delay arm: declared 0.2 s, not applied (provider does not report).
Held turns: 2 of 5 (40%); turns with a waterfall: 5.
Seconds from the caller's last sample. e2e_client = first loud audio (a filler counts). answer_start = first audio after the filler/answer boundary (answer == e2e_client when no filler). residual = time in the worker's window no span holds. p90 needs n >= 10 and p95 n >= 30 per class.

### Per class
| class / measure | p50 | p90 | p95 | n |
|---|---|---|---|---|
| **no_tool** (3 turns) | | | | |
| no_tool e2e_client | 1.62 | n<10 | n<30 | 3 |
| no_tool answer_start | 1.62 | n<10 | n<30 | 3 |
| no_tool residual | 0.05 | n<10 | n<30 | 3 |
| **knowledge** (2 turns) | | | | |
| knowledge e2e_client | 1.02 | n<10 | n<30 | 2 |
| knowledge answer_start | 3.37 | n<10 | n<30 | 2 |
| knowledge residual | 0.05 | n<10 | n<30 | 2 |

### Stage p50 per class (seconds)
| class | input_lag | eot_wait | stt | retrieval | tool | hook | hook_with_search | llm | to_tts | tts_ttfb | tts_to_play | other_speech | to_caller | residual |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| no_tool | 0.05 | 0.50 | 0.00 | - | - | 0.10 | - | 0.40 | 0.20 | 0.15 | 0.05 | - | 0.12 | 0.05 |
| knowledge | 0.05 | 0.40 | - | 1.80 | - | 0.05 | - | 0.50 | 0.15 | 0.20 | 0.05 | 0.00 | 0.12 | 0.05 |

### Per turn (marks in seconds after the caller's last sample; t_stop is epoch seconds)
| call/turn | class | t_stop | vad_end | commit | hook_end | retr_start | retr_end | llm_req | first_token | tts_req | tts_byte | server_audio | filler | answer | src | residual |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 0/0 | no_tool | 100.000 | 0.05 | 0.55 | 0.65 | - | - | 0.70 | 1.10 | 1.30 | 1.45 | 1.50 | - | 1.62 | first | 0.05 |
| 1/0 | no_tool | 120.000 | 0.05 | 0.55 | 0.65 | - | - | 0.70 | 1.10 | 1.30 | 1.45 | 1.50 | - | 1.62 | first | 0.05 |
| 2/0 | no_tool | 140.000 | 0.05 | 0.55 | 0.65 | - | - | 0.70 | 1.10 | 1.30 | 1.45 | 1.50 | - | 1.62 | first | 0.05 |
| 100/0 | knowledge | 1000.000 | 0.05 | 0.45 | 2.30 | 0.50 | 2.30 | 2.35 | 2.85 | 3.00 | 3.20 | 0.90 | 1.02 | 3.37 | client | 0.05 |
| 101/0 | knowledge | 1020.000 | 0.05 | 0.45 | 2.30 | 0.50 | 2.30 | 2.35 | 2.85 | 3.00 | 3.20 | 0.90 | 1.02 | 3.37 | client | 0.05 |
