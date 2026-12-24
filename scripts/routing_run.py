"""Run the front_door routing cases through the real model. See synapse/evals/routing_run.py and docs/ops/routing-run.md."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # run as a script
from synapse.evals.routing_run import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
