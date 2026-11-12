import os

import uvicorn

from synapse.memory.app import create_app

# loopback by default; a container sets MEMORY_HOST, publish it on 127.0.0.1 only
uvicorn.run(create_app(), host=os.environ.get("MEMORY_HOST", "127.0.0.1"), port=int(os.environ.get("MEMORY_PORT", "8801")))
