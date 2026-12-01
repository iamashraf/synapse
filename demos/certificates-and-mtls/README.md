# Certificates and mutual TLS

> Status: not recorded (PL10). The spec and `narration.json` are authored against the current product (2026-11-30); nothing has run against the live stack.

`pki.py status` lists the local CA and every service certificate with its expiry. `prove_mtls_compose.py` then proves on a scratch stack that a client with no certificate, a certificate from another CA, a client that trusts another CA, and plain http are all refused. About 1:30, 12 lines (116 words), one seat.

## Seats

| Seat | Login | On camera |
|---|---|---|
| operator | a terminal drawn as a plain page | Two command screens |

## Chapters

| Time | Chapter | Proof on screen | Function ids |
|---|---|---|---|
| tbd | Open | Title card |  |
| tbd | Dates | `pki.py status | head -7`: `ca expires ...`, `...-client expires ... (NNNh left)` | H3 |
| tbd | Refusals | `prove_mtls_compose.py` PASS lines and `N/N checks passed` | H3 |

The spec asserts every narrated claim: the CA line and leaf lines with hours left, every check PASS with no FAIL, and the four refusal labels. Each command runs off camera first; the screens show what it printed (`e2e/demo/terminal.mjs`).

## What it does not show

- Rotation (`rotate leaf`) and `trust-ca`: they restart services (owner GO).
- A hop-by-hop capture of the live stack.

## Owner steps before each take

1. DEMO_REPO has `.venv`, `.pki`, and podman with `localhost/synapse-app:latest`.
2. Certificate deadline: the leaves expire 2026-12-06; record before then or after the renewal.
3. Ports 18803 and 18801 free.
4. Clips made (see Reproduce).

## What a take changes

The proof starts and removes only the compose project `synapse-mtls-test` (a scratch PKI in a temp folder). Project `synapse` is never touched.

## Takes

| Run | Result |
|---|---|
| not recorded yet | |

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/certificates-and-mtls
scripts/demo_narration.sh certificates-and-mtls
cd e2e && DEMO_CONFIRM=1 DEMO_MTLS_PROOF_CONFIRM=1 DEMO_REPO=$HOME/github_space/synapse perl -e 'alarm 900; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/certificates-and-mtls.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D $D/operator.webm $D/certificates-and-mtls-demo.mp4
python3 scripts/check_demo_assets.py
```

From a worktree, set `DEMO_ROSTER` to the main checkout's roster and `DEMO_REPO` to the main checkout (the commands need its `.venv`, `.pki` and `.secrets`). Narration clips need the live tts service, so `scripts/demo_narration.sh` runs only with the stack up.

Dry run offline against the fixture console, no live stack (every screen says "(dry run: not run)"):

```sh
cd synapse/console/web && npm run dev:shots
cd e2e && DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 npx playwright test -c demo/playwright.config.mjs demo/certificates-and-mtls.spec.mjs
```

## Before recording: UNVERIFIED

- Checked: `node --check` and eslint (recommended rules) on the spec, the narration ids against the spec, `check_demo_assets.py`, and a fixture dry run (cards, pacing, no command run).
- Not generated: the narration clips (`scripts/demo_narration.sh` needs the live tts service). The first take also checks the line lengths against the real clips.
- Never run live: the spec itself. `pki.py status` was run by hand. `prove_mtls_compose.py` was NOT run (it starts containers); its PASS labels are read from the script.
