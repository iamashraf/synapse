import os

from synapse.providers.secrets import SecretFileError, read_secret_file
from synapse.serving import serve

from .app import create_app

MIN_PEPPER = 32  # characters


def make_app():
    """The date-of-birth step is on when DOB_PEPPER_FILE names the pepper file (mode 600, at least 32 characters; never
    an environment value). A bad file stops the start. With no file configured the service starts with the
    date-of-birth step off: /dob refuses, so no caller can reach strong_verified by voice (the voice match itself is
    unchanged and reaches no bank action)."""
    path = os.environ.get("DOB_PEPPER_FILE")
    if not path:
        return create_app()
    try:
        pepper = read_secret_file(path, entry="DOB_PEPPER_FILE").reveal()
    except SecretFileError as e:
        raise SystemExit(f"DOB_PEPPER_FILE is unusable: {e.why}") from None  # the reason, never the content
    if len(pepper) < MIN_PEPPER:
        raise SystemExit(f"DOB_PEPPER_FILE must hold at least {MIN_PEPPER} characters")
    return create_app(dob_pepper=pepper)


if __name__ == "__main__":
    # shortcut: no TLS and loopback by default; a container sets CALLSTATE_HOST, publish it on 127.0.0.1 only
    serve(make_app(), host=os.environ.get("CALLSTATE_HOST", "127.0.0.1"), port=int(os.environ.get("CALLSTATE_PORT", "8800")))
