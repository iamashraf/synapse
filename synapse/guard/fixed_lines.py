"""Fixed lines the assistant writes or says word for word, with harmless numbers in them ("3 June 1975", "last four digits").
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
_PIN_STEPS = ("Tap Enter PIN on the page, then type your customer ID, your card's last four digits and your PIN, "
              "press Send PIN, then tell me when you're done. Don't say them aloud.")  # naturalness check 3: 45 words, 3 sentences
# spoken lines (workers/lines.py, escalation_lines.py) whose number words are wording, not caller data
SPOKEN = dict(
    KEYPAD_ENTRY="First I need to check who you are. " + _PIN_STEPS,
    VOICE_FAILED="I couldn't verify you by voice. " + _PIN_STEPS,
    ENROL_SPEAK="Thanks. Please say a few sentences about anything, for about ten seconds.",
    QUEUED="I'll get a member of our team for you. It may take a minute or two.",
    TRANSFERRED="I'm passing you to another team. It may take a minute or two.",
    ONE_MOMENT="One moment.",
)
FIXED = frozenset((*CHAT_VERIFY.values(), *SPOKEN.values()))
