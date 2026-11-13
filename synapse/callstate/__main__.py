import os

from synapse.serving import serve

from .app import create_app


def make_app():
    pepper = os.environ.get("DOB_PEPPER", "")
    if len(pepper) < 32:  # the service must not run without date-of-birth hashing; the value is never echoed
        raise SystemExit("DOB_PEPPER must be set to at least 32 characters")
    return create_app(dob_pepper=pepper)


if __name__ == "__main__":
    # shortcut: no TLS and loopback by default; a container sets CALLSTATE_HOST, publish it on 127.0.0.1 only
    serve(make_app(), host=os.environ.get("CALLSTATE_HOST", "127.0.0.1"), port=int(os.environ.get("CALLSTATE_PORT", "8800")))
