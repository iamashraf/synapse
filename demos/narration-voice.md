# Narration voice

How the demo narrator is written and spoken. Lines live in `demos/<id>/narration.json`. `scripts/demo_narration.sh` turns them into WAV clips with a local engine: Orpheus (default once set up) or Kokoro (the tts service).

## Writing lines

- Talk like a colleague at the screen: contractions, plain asks, react to what appears ("There. Each card is one specialist.").
- Sentences of 6 to 12 words. Mix short and longer ones.
- No lists of nouns. Max about 20 words (8 s) per line.
- Keep `id` stable (the spec uses it). Captions stay neutral and short.

## Pauses

The script speaks each sentence on its own, then joins them with silence set by the closing mark.

| Mark | Pause after |
|------|-------------|
| `.` or `!` | 0.45 s |
| `?` | 0.8 s |
| end of line | none |

Want a longer beat? Split the sentence. Commas are not split: Kokoro already pauses on them.

## Speed, voice, polish

| Setting | How | Default |
|---------|-----|---------|
| Speed (Kokoro) | `NARRATOR_SPEED=0.9` (tts accepts 0.5 to 2.0) | 0.95 |
| Voice (Kokoro) | `NARRATOR_VOICE=bf_emma` | alternates by demo number |

Blended voices (`a+b`) are not possible: the tts service accepts only a single installed voice name.
Each line is polished with highpass 70 Hz, light compression, loudnorm to -18 LUFS and 30 ms fades. Output stays 24 kHz mono.

## Engines

| `NARRATOR_ENGINE` | What | Needs |
|---|---|---|
| `orpheus` (default) | Orpheus-3B on MLX, voice `tara`, one voice for every demo | `scripts/tts_orpheus/setup.sh` once (venv at `${TTS_LAB:-~/synapse-run/tts-lab}/orpheus-venv`, model download, no token). About 9 GB RAM, about 2.3x real time. No podman or stack. |
| `kokoro` | The tts service, voices alternate by demo number | The live stack |

If Orpheus is not set up or cannot start and the engine is not set explicitly, the script prints why and falls back to Kokoro. An explicit `NARRATOR_ENGINE=orpheus` fails instead of switching voice. Orpheus refuses to start while `playwright test` runs or another Orpheus run holds the lock.

Orpheus pipeline, per sentence: generate, check with local whisper (below `ASR_MIN=0.85` it re-rolls up to `ASR_REROLLS=2` times with another seed and keeps the best), trim silence over 0.5 s down to 0.3 s, speed up by `NARRATOR_SPEED` (tempo factor, default 1.05, gives about 2.4 to 3.1 words/s). Per line: same gaps, highpass, compression, loudnorm -18 LUFS, limiter, fades as Kokoro. Lines still under the threshold are listed as a WARNING and in `report.json`; the demo is not blocked, so read it. Respellings for the model only (never captions) live in `scripts/tts_orpheus/pronounce.txt`. `NARRATOR_VOICE=leo` picks another Orpheus voice.

No one has listened to the Orpheus output yet; the numbers are objective only. Measured on an earlier demo (since removed): 4.5 to 6.8 s per line, -17.3 to -18.0 LUFS, similarity 0.89 to 1.00, one re-roll.

## Regenerate

```sh
scripts/demo_narration.sh j1-lost-card-chat                 # Orpheus
NARRATOR_ENGINE=kokoro PKI_DIR=$PWD/.pki/live/agent-client scripts/demo_narration.sh j1-lost-card-chat
```

This writes `$DEMO_OUT/j1-lost-card-chat/narration/<id>.wav` and `durations.json`. Longer clips shift the demo's timing, so re-record the demo after.
