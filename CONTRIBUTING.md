# Contributing

Thanks for helping. This file covers setup, tests and style. Open an issue before a large change so we can agree on the shape first.

## Setup

Follow [docs/1-start-cloud.md](docs/1-start-cloud.md) or [docs/1-start-local.md](docs/1-start-local.md). Unit tests need only the Python environment:

```sh
UV_PYTHON_DOWNLOADS=never uv sync --locked --group pki --group langgraph
```

## Tests

| Command | When |
|---|---|
| `scripts/run_tests.py changed` | While you work |
| `scripts/run_tests.py fast` | Before you open a pull request |
| `scripts/test_fast.sh` | The smoke tier CI runs |
| `scripts/check_docs_commands.sh` | After you change a setup doc |
| `scripts/ci_local.sh` | The CI steps in a throwaway Linux container (Podman) |

The CI workflow (`.github/workflows/ci.yml`) is manual only: it never runs on push. Run it from the Actions tab or locally with `scripts/ci_local.sh`.

Tests marked `needs_models` need `scripts/fetch_models.py` first. Tiers and markers are in [docs/4-testing.md](docs/4-testing.md). A test that passes only sometimes counts as failing.

## Style

- Match the code around your change. Keep diffs small and on topic.
- Comment only the why the code cannot show.
- Write docs for a skimming engineer: short sentences, active voice, tables for options.
- Never commit secrets, `.env`, `.secrets/`, `.pki/`, `models/` or `vendor/`.
- One logical change per commit, with a message that says what changed and why.
