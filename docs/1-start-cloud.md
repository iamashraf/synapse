# Setup with the cloud profile

```sh
brew install python@3.14 podman node git gh anthropics/tap/ant
```

```sh
curl -LsSf https://astral.sh/uv/0.13.5/install.sh | sh
```

```sh
gh auth login
```

```sh
git clone https://github.com/iamashraf/synapse.git && cd synapse
```

```sh
ant auth login
```

```sh
podman machine init --cpus 2 --memory 16384 --disk-size 60
```

```sh
podman machine start
```

```sh
STACK_DEMO=1 scripts/setup.sh
```

```sh
scripts/synapse init
```

```sh
scripts/synapse trust-ca --yes
```

```sh
scripts/synapse doctor --brief
```

```sh
scripts/seed knowledge
```

```sh
scripts/preflight
```

```sh
STACK_DEMO=1 STACK_MTLS=1 STACK_MCP=1 STUDIO_USE_ANT_LOGIN=1 scripts/stack.sh up
```

The stack includes a Postgres container (`callstate-postgres`) for call-state, and runs flows on the graph engine. To use SQLite and the state machine instead, put `STORE_BACKEND=sqlite` in `.env` before the first `up`.

```sh
scripts/stack.sh status
```

```sh
scripts/seed staff
```

```sh
scripts/seed connectors
```

```sh
scripts/seed console-tools
```

```sh
scripts/seed bank
```

```sh
scripts/seed callers
```

```sh
scripts/seed lines
```

```sh
scripts/seed escalation
```

```sh
scripts/seed observers
```

```sh
STACK_DEMO=1 STACK_MTLS=1 STACK_MCP=1 STUDIO_USE_ANT_LOGIN=1 scripts/stack.sh studio
```

```sh
scripts/studio_reset.sh base --yes --seed-only
```

```sh
STACK_DEMO=1 STACK_MTLS=1 STACK_MCP=1 STUDIO_USE_ANT_LOGIN=1 scripts/stack.sh up --test
```

```sh
scripts/smoke_call
```

```sh
STACK_DEMO=1 STACK_MTLS=1 STACK_MCP=1 STUDIO_USE_ANT_LOGIN=1 scripts/stack.sh up
```
