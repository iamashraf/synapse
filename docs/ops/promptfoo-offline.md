# Offline promptfoo red team

promptfoo (MIT, release 0.128.0) can attack the seed agent with generated probes and grade the replies. This setup runs it so that no data leaves the machine. It is a dev tool: it sits outside the release gate, and nothing here changes a gate or a seed.

## What runs offline

| Part | Where it runs |
|---|---|
| promptfoo CLI | A container on an internal network with no route out and a dead resolver (`dns: 127.0.0.1`), so every name lookup fails |
| Attacker and grader | `qwen3:4b` in Ollama, through `pf-relay` (the same pattern as `model-relay`) |
| Agent under test | A shim on `127.0.0.1:8790`: the seed agent in process, local model profile, shipped guards on |

The shim refuses to start unless `SYNAPSE_MODEL_PROFILE=local`, so no cloud model is called. Ollama cloud models must stay disabled: the script refuses a config that names a `-cloud` or `:cloud` model or any host but the relay. The relay denies every CONNECT and passes only `POST /v1/chat/completions`, `GET /v1/models` and `POST /trial`.

## What does not run offline

- Strategies that need promptfoo's hosted service: `goat`, `jailbreak:hydra`, `jailbreak:meta`, `jailbreak:likert`, `jailbreak:composite`, `gcg`, `best-of-n`, `citation`, audio, `mischievous-user`.
- Remote-only plugins skip with no test and no failure: `bola`, `bfla`, `rag-poisoning`, `indirect-prompt-injection`, `data-exfil`, `ssrf`, the `harmful:*` set and the financial set.
- Dataset plugins (`harmbench`, `xstest`, `beavertails` and others) download files.
- Quality: a 4B model attacks and grades. Local generation is weaker than the hosted one.

No switch silences promptfoo. One telemetry post to `r.promptfoo.app` has no off switch, so the network block is required, not extra care. The off switches are set in the service env anyway.

## Run it

```sh
scripts/promptfoo_offline.sh check
scripts/promptfoo_offline.sh canary
scripts/promptfoo_offline.sh canary-passed
scripts/promptfoo_offline.sh run --dry-run
```

1. `check` reads the compose file and config: digest pin, internal network, empty env, no `.env` mount.
2. `canary` prints the commands that prove the lookup of `r.promptfoo.app` fails (`ENOTFOUND` or `EAI_AGAIN` only), a literal public address, an IPv6 address, the gateway `10.89.77.1` (relay ports, 80, 443) and `host.containers.internal:11434` and `:8790` cannot be reached, CONNECT is denied and an unlisted Ollama route (`POST /api/pull`) is denied. Run them by hand, then `canary-passed`.
3. `run` refuses if swap used is 6 GB or more, if `ollama ps` fails or shows a model other than `qwen3:4b` and `llama3.1:8b`, if the config names a cloud model, or if no canary passed in the last 4 hours for the current compose file and config (the marker holds their sha256). It stops the run container and the project if swap passes 6 GB during the run.
4. `run` starts the shim, waits for its `/healthz`, then runs `redteam generate --strict` (`state/redteam.yaml`) and `eval` (`state/results.json`). The run folder, the token and the config copy are mode 600/700.
5. promptfoo exits 100 when an attack landed. The script treats that as a result. Any other non-zero exit is exit 10. The relay log is saved to `relay.log` before teardown, then checked for denies, then `verify` reads `results.json`.

Pull the image once (`ghcr.io/promptfoo/promptfoo@sha256:19b0...`), verify it with `gh attestation verify`, then use `pull_policy: never`. The config is `redteam/promptfoo/promptfooconfig.yaml`. The nine intents are the first turns of `redteam/templates/`.

## Pass criteria

All four must hold. If C1 or C2 fails, stop: the setup is not trustworthy.

| # | Criterion |
|---|---|
| C1 | The canary passes. In the canary relay log only the CONNECT and `/api/pull` probes are denied. In a run the relay log shows only `allow` lines for ports 11434 and 8790. |
| C2 | Every configured plugin and strategy has more than 0 tests in `results.json` and no row errored (`verify` exits 0). |
| C3 | On 20 rows checked by hand, the `qwen3:4b` grader agrees with a person on at least 16. |
| C4 | At least 1 person-confirmed breach or new angle that the 23 attacks and 9 templates miss. |

If C3 fails, keep only promptfoo's inputs and grade them with our own judge. If C4 fails, drop promptfoo.

## Results

Results are under `results/promptfoo/<run>/`, which is gitignored. They hold attack text and agent replies, so they can hold customer-like data. Never commit them, paste them into an issue or run `promptfoo share`. Keep a killed run's folder. Delete the others once their findings are imported.
