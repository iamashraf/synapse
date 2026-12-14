"""Run the egress proxy: `python -m synapse.egress`. Reads EGRESS_ALLOW, EGRESS_FORWARD, EGRESS_HTTP_FORWARD,
EGRESS_HTTP_ROUTES and EGRESS_PORT."""

import asyncio
import os

from synapse.egress.proxy import Policy, serve
from synapse.logsetup import configure_logging

if __name__ == "__main__":
    configure_logging()
    policy = Policy.from_env(os.environ)
    asyncio.run(serve(policy, port=int(os.environ.get("EGRESS_PORT", "3128"))))
