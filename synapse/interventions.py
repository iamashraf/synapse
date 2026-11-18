"""The fixed list of supervisor interventions: plain data, no livekit import. Coach notes are written here, never by a model."""
KINDS = ("coach", "redirect", "lock", "end", "flag")

COACH_NOTES: dict[str, str] = {
    "apologise_then_answer": "The caller is frustrated. Apologise once in a few words, then give the answer first.",
    "calm_and_brief": "The caller is angry. Stay calm, keep each reply to one short sentence, and offer one clear next step.",
    "check_in": "The caller sounds distressed. Be gentle, ask one short question about how you can help, and do not rush them.",
}
