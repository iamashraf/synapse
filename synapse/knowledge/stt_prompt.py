"""The speech-to-text prompt: product names for Whisper to spell right. Corpus text only, never what a caller said.

STT_PROMPT is explicit text. STT_PROMPT_FROM_CORPUS=1 builds it from the product names the worker already holds
(search_aliases.json: it has no catalogue of document titles to read without a call). Both unset: empty, and no request carries a prompt.
"""
import json
import logging
import os
import re

log = logging.getLogger("synapse.stt")

# Whisper reads about 224 prompt tokens. At about 4 characters a token, 800 characters is a conservative 200.
PROMPT_MAX_CHARS = 800


def clip(text: str, limit: int = PROMPT_MAX_CHARS) -> str:
    """Whitespace collapsed, then cut at the last whole word that fits."""
    words = re.sub(r"\s+", " ", text).strip().split(" ")
    out = ""
    for word in words:
        nxt = f"{out} {word}" if out else word
        if len(nxt) > limit:
            break
        out = nxt
    return out


def prompt_from_titles(titles) -> str:
    """Titles deduplicated (case-insensitive, first spelling kept, order kept), joined by commas, clipped to PROMPT_MAX_CHARS."""
    seen: dict[str, str] = {}
    for title in titles:
        t = re.sub(r"\s+", " ", str(title)).strip()
        if t:
            seen.setdefault(t.lower(), t)
    return clip(", ".join(seen.values()))


def corpus_titles() -> list[str]:
    """Product names from search_aliases.json. Empty, with one warning, when the file cannot be read."""
    try:
        from synapse.knowledge.answers import ALIASES_PATH
        data = json.loads(ALIASES_PATH.read_text(encoding="utf-8"))
        titles = [*data["products"], *data["aliases"].values()]
        if not all(isinstance(t, str) for t in titles):
            raise ValueError("names are not all text")
        return titles
    except (OSError, ValueError, KeyError, AttributeError, TypeError) as e:
        log.warning(json.dumps({"event": "stt_prompt_corpus_unavailable", "error_type": type(e).__name__}))
        return []


def stt_prompt(env=os.environ) -> str:
    """STT_PROMPT if set, else the corpus prompt when STT_PROMPT_FROM_CORPUS=1, else empty."""
    if explicit := (env.get("STT_PROMPT") or "").strip():
        return clip(explicit)
    return prompt_from_titles(corpus_titles()) if env.get("STT_PROMPT_FROM_CORPUS") == "1" else ""
