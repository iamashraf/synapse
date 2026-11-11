import os

import uvicorn

from synapse.memory.app import create_app

# loopback only, never 0.0.0.0
uvicorn.run(create_app(), host="127.0.0.1", port=int(os.environ.get("MEMORY_PORT", "8801")))
