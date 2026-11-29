"""Fixed written lines the assistant says word for word, with harmless numbers in them ("3 June 1975", "6-digit").
mask_display shows them as they are: a whole-text match only, so a caller or a model that adds one more character is masked as usual."""
CHAT_VERIFY = dict(
    ASK_ID="To check who you are, please type your customer ID (it starts with C).",
    ASK_DOB="Thanks. Now please type your date of birth, for example 3 June 1975.",
    ASK_CODE="I've sent a 6-digit code to the demo phone panel. Please type it here.",
    ID_RETRY="I couldn't read that. Please type your customer ID again (C and four digits).",
    DOB_RETRY="That didn't match. Please type your date of birth once more.",
    CODE_RETRY="That code didn't match. Please type it again.",
    CODE_DEAD="That code can't be used any more. I'll send a new one: please type your date of birth again.",
)
FIXED = frozenset(CHAT_VERIFY.values())
