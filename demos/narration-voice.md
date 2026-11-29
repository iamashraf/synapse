# Narration voice

How the demo narrator is written and spoken. Lines live in `demos/<id>/narration.json`. `scripts/demo_narration.sh` speaks them with one locked voice: Kokoro `af_heart` through the stack's tts service.

## The lock

`demos/narration.lock.json` is the only place the narrator is set. The script refuses any `NARRATOR_*` variable and has no other engine or voice to fall back to. To change the voice, edit the lock and regenerate every demo's clips.

| Key | Value | Why |
|-----|-------|-----|
| `engine`, `voice` | `kokoro`, `af_heart` | Approved by the owner: clear and bright. |
| `speed` | 1.0 | About 3 words/s: 2.98 words/s over the 28 lines of chat-becomes-a-call (pauses included). 1.0 is the cap. |
| `tts` | kokoro-onnx 0.4.7, model and voices sha256 | The service exposes no revision, so the lock pins what the tts image is built from. The script checks the pins against `deploy/manifest.toml` and `deploy/tts/requirements.lock`. |
| `polish` | `highpass=f=70`, `equalizer=f=220:t=q:w=1:g=-3` | Measured on third-octave bands: `af_heart` sits about 5 dB hot at 200 to 250 Hz against 500 Hz. Its 2 to 10 kHz is already above the usual speech spectrum, so no presence or high-shelf boost. No compressor. |
| `loudness` | I -16 LUFS, TP -2 dBTP, LRA 11 | Per clip and for the final mix. The limiter ceiling leaves 0.5 dB for the Opus encode, so the tracked MP4 stays at or under -1.5 dBTP. |
| `asr` | whisper-small, min 0.95 | The gate on each finished clip. |
| `call_audio` | -16 LUFS, duck -15 dB, max boost 12 dB | Used by the mux. |
| `encode` | Opus 64k, `application audio`, 48 kHz mono | AAC 128k only with `--aac`. |

Changing any byte of the lock changes its sha256. Clips made under an older lock are refused by the spec helper and the mux.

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

## Per clip

1. Speak each sentence, join with the pauses, apply the polish.
2. Measure integrated loudness. Apply the exact gain to -16 LUFS, then a 4x oversampled limiter at -2 dBTP. A clip too short to measure takes the median gain.
3. Measure again and correct once for what the limiter took off. Add 30 ms fades.
4. Fail if a clip over 1 s lands outside -16 +/- 0.5 LUFS or over -1.8 dBTP.
5. ASR gate: transcribe each clip with the local whisper and compare letters and digits to the text. Under 0.95 fails: reword the line. Without the whisper venv (`scripts/tts_orpheus/setup.sh` makes it) the gate prints a loud skip.

`loudnorm linear=true` is not used for step 2: it lowers the gain when the peak would pass the ceiling, so the clip ends under target.

Measured on chat-becomes-a-call: every clip at -16.0 to -16.2 LUFS, true peak -1.3 to -2.4 dBTP, ASR 0.95 to 1.00 (`desk-ready` is heard as "The agent press is ready", 0.950).

## Regenerate

```sh
PKI_DIR=$PWD/.pki/live/agent-client scripts/demo_narration.sh <id>
scripts/demo_narration.sh --sample     # one clip of the locked voice in $DEMO_OUT/narrator-sample/
```

This writes `$DEMO_OUT/<id>/narration/<line id>.wav`, `durations.json` (with the lock's sha256 as `_lock`) and `asr.txt`. Longer clips shift the demo's timing, so re-record the demo after.
