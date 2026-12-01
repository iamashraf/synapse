# Flow command line: do it by hand

Use a throwaway worktree, never the main checkout: these commands write `flows/`. Run from the worktree root with the project environment.

## Steps

1. Write three files under `results/`: `bd06_cli_v1.yaml` (flow `bd06_cli`: one AI step `help` with `on: {timeout: bye, max_turns: bye}`, and `bye: {type: end}`), `bd06_cli_v2.yaml` (the timeout goes to a new `human` step of type `escalate`, queue `general`) and `bd06_cli_broken.yaml` (the timeout goes to `nowhere`).
2. `python -m synapse.flow validate results/bd06_cli_broken.yaml`. Expect two issue lines and exit code 1.
3. `python -m synapse.flow validate results/bd06_cli_v1.yaml`. Expect no output and exit code 0.
4. `python -m synapse.flow add bd06_cli results/bd06_cli_v1.yaml`, then `python -m synapse.flow publish bd06_cli v001 --reason "first release"`.
5. Add and publish v2 the same way, with the reason "adds a person step".
6. `python -m synapse.flow bind bd06_line bd06_cli@v002 --test-only --label "CLI test line"`. Then `python -m synapse.flow status`: expect v002 active and the line on v002.
7. `python -m synapse.flow rollback bd06_cli --reason "version 2 was wrong"`. Expect v001 active and the line on v001.
8. `python -m synapse.flow unbind bd06_line`, then `python -m synapse.flow audit | tail -9`. Expect each step as a row, the reasons, and the chain head.

## Reset

Remove the worktree: `git worktree remove --force <dir>`.
