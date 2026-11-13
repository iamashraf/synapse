"""The container health check: `python -m synapse.workers.health` exits 0 only when the worker's own port answers and
the speech services answer."""
import os
import sys

import httpx

from synapse.workers import faults


def main() -> int:
    try:
        httpx.get(f"http://127.0.0.1:{os.environ.get('WORKER_PORT', '8821')}/", timeout=faults.PROBE_TIMEOUT).raise_for_status()
        for probe in faults.default_probes().values():
            probe()
    except Exception as e:
        print(f"unhealthy: {type(e).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
