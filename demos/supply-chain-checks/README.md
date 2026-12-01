# Supply chain checks

> Status: not recorded (PL13). The spec and `narration.json` are authored against the current product (2026-11-30); nothing has run against the live stack.

Four checks: no credential inline in compose, every secret file mode 600, every download pinned in `deploy/manifest.toml` with its SHA-256 and approved, and a scan report per image for HIGH and CRITICAL findings. About 1:30, 10 lines (114 words), one seat.

## Seats

| Seat | Login | On camera |
|---|---|---|
| operator | a terminal drawn as a plain page | Four command screens |

## Chapters

| Time | Chapter | Proof on screen | Function ids |
|---|---|---|---|
| tbd | Open | Title card |  |
| tbd | Inline credentials | `check_compose_secrets.py`: `PASS (none)`, exit 0 |  |
| tbd | Secret files | `synapse doctor | grep ...` |  |
| tbd | Manifest | `verify_manifest.py files --strict && ... approved`: silent, exit 0 |  |
| tbd | Scans | one line per image: `Total: N (HIGH: ..., CRITICAL: ...)` or none |  |

The spec asserts every narrated claim: `PASS (none)` and exit 0, the mode-600 doctor line, silent manifest checks with exit 0, and a scan line for `synapse-app`. Each command runs off camera first; the screens show what it printed (`e2e/demo/terminal.mjs`).

## What it does not show

- Fixing a finding or bumping a base image.
- The scan itself, unless `DEMO_SCAN_RUN=1`.

## Owner steps before each take

1. DEMO_REPO has `.venv` and `.secrets`.
2. Scan reports in `results/stack/scans` (run `scripts/scan_images.sh`: pinned trivy image, needs podman and network), or set `DEMO_SCAN_RUN=1` to let the spec run it into scratch (up to 45 minutes).
3. UNVERIFIED: the scan screen was not run by the authoring session.
4. Clips made (see Reproduce).

## What a take changes

With `DEMO_SCAN_RUN=1`: throwaway `podman run --rm` and `podman save` jobs, report files in scratch. Otherwise nothing.

## Takes

| Run | Result |
|---|---|
| not recorded yet | |

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/supply-chain-checks
scripts/demo_narration.sh supply-chain-checks
cd e2e && DEMO_CONFIRM=1 DEMO_REPO=$HOME/github_space/synapse perl -e 'alarm 3600; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/supply-chain-checks.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D $D/operator.webm $D/supply-chain-checks-demo.mp4
python3 scripts/check_demo_assets.py
```

From a worktree, set `DEMO_ROSTER` to the main checkout's roster and `DEMO_REPO` to the main checkout (the commands need its `.venv`, `.pki` and `.secrets`). Narration clips need the live tts service, so `scripts/demo_narration.sh` runs only with the stack up.

Dry run offline against the fixture console, no live stack (every screen says "(dry run: not run)"):

```sh
cd synapse/console/web && npm run dev:shots
cd e2e && DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 npx playwright test -c demo/playwright.config.mjs demo/supply-chain-checks.spec.mjs
```

## Before recording: UNVERIFIED

- Checked: `node --check` and eslint (recommended rules) on the spec, the narration ids against the spec, `check_demo_assets.py`, and a fixture dry run (cards, pacing, no command run).
- Not generated: the narration clips (`scripts/demo_narration.sh` needs the live tts service). The first take also checks the line lengths against the real clips.
- Never run live: the spec itself. `check_compose_secrets.py`, the doctor lines and the two manifest checks were run by hand. `scan_images.sh` was NOT run; its `Total:` line format is trivy's.
