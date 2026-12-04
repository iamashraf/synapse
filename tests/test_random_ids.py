"""The conftest keeps digits out of random ids, so an assert that a PIN is absent cannot hit one by chance."""
import re
import secrets
import uuid


def test_ids_made_in_a_test_have_no_digits_and_keep_their_shape():
    assert re.fullmatch(r"[a-f]{32}", secrets.token_hex(16))
    assert re.fullmatch(r"[A-Za-z_-]{32}", secrets.token_urlsafe(24))
    u = uuid.uuid4()
    assert u.version == 4 and re.fullmatch(r"[a-f]{12}4[a-f]{3}[89ab][a-f]{15}", u.hex)  # the two fixed UUID digits stand alone
    assert secrets.token_hex(16) != secrets.token_hex(16)
