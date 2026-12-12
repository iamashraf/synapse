"""The caller-data baseline: the reserved class ids and cue phrases no policy can remove, loosen or redefine. Code, hashed so a worker can tell
it has the same one as the studio that gated a policy. Everything else (the other cue lists, thresholds, identifier
classes) is the sensitivity policy, data a studio block holds (sensitivity_default.json is its first version)."""
import hashlib
import json

# class id -> kind. Every one is always masked, in the model's view and in what is stored.
CLASSES: dict[str, str] = {"pin": "secret", "otp": "secret", "cvv": "secret", "password": "secret", "card_number": "secret",
                           "card_last4": "secret", "date_of_birth": "secret", "customer_id": "secret", "account_number": "personal"}

# Regex fragments (the guard's number grammar is code too), by what they open: `cue` a line that names a secret, `card` a
# card-number cue window, `birth` a line about a birth. The policy's literal phrases are added to these.
CUES: dict[str, tuple[str, ...]] = {
    "cue": (r"p[ .\-]{0,2}i[ .\-]{0,2}n(?: ?code)?s?", r"pass ?code", r"password", r"cvv2?", r"cvc2?", r"security[\s-]{0,3}code",
            r"one[\s-]{0,3}time[\s-]{0,3}code", r"otp"),
    "card": (r"card[\s-]{0,3}number",),
    # who the caller is: never an identifier a slot may pass, and a line that asks for one blocks a pass
    "identity": (r"customer[\s-]{0,3}(?:number|no|num|id|identifier|ref(?:erence)?)", r"member[\s-]{0,3}(?:number|no|num|id)",
                 r"account[\s-]{0,3}(?:number|no|num|id|ref(?:erence)?)", r"(?:reference|ref)\s+(?:to|for|of)\s+(?:your|my|the)\s+account",
                 r"sort[\s-]{0,3}code", r"iban"),
    "birth": (r"born", r"birth", r"birthday", r"dob", r"date[\s-]{0,3}of[\s-]{0,3}birth"),
}

# Words an identifier class's id, title or label may never contain: the gate refuses a class that names a secret.
NAME_WORDS: tuple[str, ...] = ("pin", "pins", "otp", "cvv", "cvc", "cv2", "password", "passcode", "security", "secret", "code", "card",
                               "birth", "born", "birthday", "dob", "customer", "account", "verification", "access")

SENSITIVITY_BASELINE_SHA = hashlib.sha256(json.dumps({"classes": CLASSES, "cues": CUES, "names": NAME_WORDS}, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
