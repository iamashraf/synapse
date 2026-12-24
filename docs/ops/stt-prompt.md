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

1. Pick one recorded clip where the caller says a product name (for example "Cash ISA").
2. Restart Whisper with neither `STT_PROMPT` nor the shim. Transcribe the clip with curl (`-F file=@clip.wav -F model=... -F response_format=json`). Note the text.
3. Restart Whisper with `STT_PROMPT_SHIM=1`. Send the same request plus `-F prompt="Premier, Cash ISA, Everyday"`.
4. Compare. The prompt works if the spelling changes toward the prompt. Same text on a clip Whisper already got wrong is a fail: check the server log, then try `STT_PROMPT_SHIM=1` with a prompt that starts with the misheard word's correct form.
5. Only then set `STT_PROMPT_FROM_CORPUS=1` on the agent worker and console.
