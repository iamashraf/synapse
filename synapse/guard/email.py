"""Email addresses in free text a person typed (the feedback comment). Bounded quantifiers: no backtracking blow-up on long input."""
import re

_EMAIL = re.compile(r"[\w.+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63}){1,8}")


def mask_email(text: str) -> str:
    return _EMAIL.sub("[email withheld]", text)
