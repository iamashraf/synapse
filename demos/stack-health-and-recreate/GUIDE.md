# Stack health and recreate: do it by hand

These steps repeat the demo without the spec. Everything runs in a terminal in the repo checkout (it needs `.venv`).

## Steps

1. `scripts/stack.sh status`. Expect each service `running healthy`.
2. `curl -sS http://127.0.0.1:8900/api/health`. Expect `"ok":true`.
3. `env STACK_DEMO=1 STACK_MTLS=1 STUDIO_USE_ANT_LOGIN=1 scripts/stack.sh precheck knowledge`. Expect "precheck ok".
4. Same with `recreate knowledge`. Then `scripts/stack.sh status | grep knowledge` until `running healthy`.

## Reset

One service recreated with `up -d --no-deps --force-recreate`; its volumes stay. `DEMO_RECREATE_SERVICE` picks another (never livekit or langfuse-web).
