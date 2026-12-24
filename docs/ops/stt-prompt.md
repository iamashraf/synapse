# Speech-to-text prompt

Whisper can spell product names right when it is given a prompt. This is config only and **off by default**: with nothing set, no request carries a prompt. It is **not verified against a live Whisper yet**.

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `STT_PROMPT` | empty | Explicit prompt text. Wins over the corpus. |
| `STT_PROMPT_FROM_CORPUS` | `0` | `1`: build the prompt from the product names in `synapse/knowledge/search_aliases.json`. Empty, with one warning, if the file is unreadable. |
| `STT_PROMPT_SHIM` | `0` | `1` on the Whisper server only: map the form field `prompt` to Whisper's `initial_prompt`. |

The prompt is clipped to 800 characters (about 200 tokens; Whisper reads about 224) at a whole word. Only corpus or operator text goes in. Caller speech never does.

## Why the shim

`mlx_audio`'s route accepts `prompt` but passes the model only the arguments `generate()` names. Whisper names `initial_prompt`, so `prompt` is dropped. `synapse/tls/serve_stt.py` wraps `Model.generate` in its own process; `.venv-stt` is not edited.

The existing `premiere` to `Premier` alias in `search_aliases.json` stays as the fallback.

## Runbook step for the next live window (not done yet)

Env rows `STT_PROMPT`, `STT_PROMPT_FROM_CORPUS` and `STT_PROMPT_SHIM` are wired in `deploy/compose.yaml` and `scripts/stack.sh` (shim: mTLS Whisper only) with empty or 0 defaults.

Known side effect to look for: Whisper can leak prompt words into the transcript of unrelated speech.

1. Pick two recorded clips: clip A says a product word (for example "Cash ISA"); clip B has no product word.
2. Restart Whisper with the shim off and no prompt. Transcribe both clips with curl (`-F file=@clip.wav -F model=... -F response_format=json`). Keep both texts.
3. Restart Whisper with `STT_PROMPT_SHIM=1`. Send both clips again with `-F prompt="Premier, Cash ISA, Everyday"`.
4. Pass only if both hold: clip A has the product word right with the prompt, and clip B's transcript is identical with and without the prompt.
5. If clip B changes (a prompt word leaks in), do not enable it. Try a shorter prompt, or leave it off.
6. Only then set `STT_PROMPT_FROM_CORPUS=1` for the agent and console.
