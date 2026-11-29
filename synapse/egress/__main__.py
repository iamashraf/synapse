"""Run the egress proxy: `python -m synapse.egress`. Reads EGRESS_ALLOW, EGRESS_FORWARD, EGRESS_HTTP_FORWARD,
EGRESS_HTTP_ROUTES and EGRESS_PORT."""

import asyncio
import logging
import os

from synapse.egress.proxy import Policy, serve

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    policy = Policy.from_env(os.environ)  # an empty allow-list stops startup
    asyncio.run(serve(policy, port=int(os.environ.get("EGRESS_PORT", "3128"))))
