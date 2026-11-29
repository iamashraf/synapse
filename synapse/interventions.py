"""The fixed list of supervisor interventions: plain data, no livekit import. Coach notes are written here, never by a model."""
KINDS = ("coach", "redirect", "lock", "end", "flag")

COACH_NOTES: dict[str, str] = {
    "apologise_then_answer": "The caller is frustrated. Apologise once in a few words, then give the answer first.",
    "calm_and_brief": "The caller is angry. Stay calm, keep each reply to one short sentence, and offer one clear next step.",
    "check_in": "The caller sounds distressed. Be gentle, ask one short question about how you can help, and do not rush them.",
}

# The structured hand-back (HITL phase 3): a person who held the call hands it back with closed codes only. The assistant's
# note is built here from those codes; no staff text ever reaches the model.
HANDBACK_DISPOSITIONS = ("resolved", "callback_needed", "no_answer")  # the wrap-up's list without "transferred"
HANDBACK_TOPICS: dict[str, str] = {
    "card_lost": "the lost or stolen card",
    "card_freeze": "freezing a card",
    "card_replacement": "a replacement card",
    "balance": "the account balance",
    "transactions": "recent transactions",
    "complaint": "the complaint",
    "other": "another question",
}
HANDBACK_MOODS: dict[str, str] = {
    "calm": "",
    "upset": "The caller was upset: be brief and kind.",
    "confused": "The caller was confused: use short, plain steps.",
}


def handback_note(summary: dict) -> str | None:
    """The fixed note for the assistant's next turn from a hand-back's closed summary; None for anything off the lists.
    The colleague's "identity checked" never relaxes verification: only a "no" is told, so the assistant stays careful."""
    try:
        done, todo, mood, checked = list(summary["done"]), list(summary["todo"]), summary["mood"], summary["identity_checked"]
    except (KeyError, TypeError):
        return None
    if not all(t in HANDBACK_TOPICS for t in done + todo) or mood not in HANDBACK_MOODS or not isinstance(checked, bool):
        return None
    parts = ["A colleague spoke with the caller and has handed the call back to you. Do not ask the caller to repeat what they told your colleague."]
    if done:
        parts.append("Your colleague dealt with: " + ", ".join(HANDBACK_TOPICS[t] for t in done) + ". Do not ask about these again.")
    parts.append("Still to do: " + ", ".join(HANDBACK_TOPICS[t] for t in todo) + ". Offer the first of these next." if todo
                 else "Nothing is left to do: ask whether there is anything else.")
    if HANDBACK_MOODS[mood]:
        parts.append(HANDBACK_MOODS[mood])
    if not checked:
        parts.append("Your colleague did not check who the caller is.")
    return " ".join(parts)
