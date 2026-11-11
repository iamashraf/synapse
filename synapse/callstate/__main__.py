import os

import uvicorn

from .app import create_app

# shortcut: loopback only, no TLS; put a TLS proxy in front before any non-local use
uvicorn.run(create_app(), host="127.0.0.1", port=int(os.environ.get("CALLSTATE_PORT", "8800")))
