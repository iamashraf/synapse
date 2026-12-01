# Setup checks and preflight: do it by hand

These steps repeat the demo without the spec. Everything runs in a terminal in the repo checkout (it needs `.venv`).

## Steps

1. `scripts/synapse doctor`. Expect OK lines and, maybe, WARN lines (advice).
2. `scripts/synapse status`. Expect each service `running healthy`.
3. In a clean worktree (`git status flows/` empty): `.venv/bin/python scripts/preflight.py --web-dir <main>/synapse/console/web/dist --gateway-port 18901 --callstate-port 18902`. Expect PASS lines; NOT YET means a screen is not built; only FAIL exits 1.

## Reset

Temp folders and loopback listeners for the length of the run. Scratch file `$DEMO_OUT/setup-cli-and-preflight/scratch/preflight.txt`.
