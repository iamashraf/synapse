# One-machine stack: do it by hand

These steps read the stack's health and its compose files. Nothing is started or stopped. Run from the main checkout with the stack up.

## Steps

1. Run `scripts/stack.sh status`. Expect one line per service, each `running healthy`, including six `langfuse-` lines and `whisper`. The exit code is 0.
2. List the base compose services: `awk '/^services:/ {s=1; next} /^[^ #]/ {s=0} s && /^  [a-z][a-z-]*:/ {print $1}' deploy/compose.yaml | tr -d ':' | paste -sd' ' -`. Expect agent, callstate, memory, knowledge, tts, livekit and the Langfuse services.
3. Run `grep -n 'profiles:' deploy/compose.yaml`. Expect the profiles `studio-assistant`, `otel` and `observer`.
4. Run `ls deploy/compose*.yaml`. Expect the overlays: demo, demo-mtls, mtls, otel, local-models, studio-ant-login and test.

## Reset

Nothing changed.
