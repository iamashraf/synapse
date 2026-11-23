# Narration voice

How the demo narrator is written and spoken. Lines live in `demos/<id>/narration.json`. `scripts/demo_narration.sh` turns them into WAV clips with the local Kokoro tts service.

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
| Speed | `NARRATOR_SPEED=0.9` (tts accepts 0.5 to 2.0) | 0.95 |
| Voice | `NARRATOR_VOICE=bf_emma` | alternates by demo number |

Blended voices (`a+b`) are not possible: the tts service accepts only a single installed voice name.
Each line is polished with highpass 70 Hz, light compression, loudnorm to -18 LUFS and 30 ms fades. Output stays 24 kHz mono.

## Regenerate

```sh
PKI_DIR=$PWD/.pki/live/agent-client scripts/demo_narration.sh 23-agents
```

This writes `$DEMO_OUT/23-agents/narration/<id>.wav` and `durations.json`. Longer clips shift the demo's timing, so re-record the demo after.
