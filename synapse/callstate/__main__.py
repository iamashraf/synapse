import os

from synapse.serving import serve

from .app import create_app

# shortcut: no TLS and loopback by default; a container sets CALLSTATE_HOST, publish it on 127.0.0.1 only
serve(create_app(), host=os.environ.get("CALLSTATE_HOST", "127.0.0.1"), port=int(os.environ.get("CALLSTATE_PORT", "8800")))
