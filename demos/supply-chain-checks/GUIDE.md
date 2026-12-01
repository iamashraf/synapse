# Supply chain checks: do it by hand

These steps repeat the demo without the spec. Everything runs in a terminal in the repo checkout (it needs `.venv`).

## Steps

1. `.venv/bin/python scripts/check_compose_secrets.py; echo "exit $?"`. Expect `PASS (none)` and `exit 0`.
2. `scripts/synapse doctor | grep secret.files`. Expect "all secret files present, mode 600".
3. `.venv/bin/python scripts/verify_manifest.py files --strict && .venv/bin/python scripts/verify_manifest.py approved; echo "exit $?"`. Expect `exit 0` only.
4. `scripts/scan_images.sh`, then read `results/stack/scans/*.txt`. A `Total:` line means findings.

## Reset

With `DEMO_SCAN_RUN=1`: throwaway `podman run --rm` and `podman save` jobs, report files in scratch. Otherwise nothing.
