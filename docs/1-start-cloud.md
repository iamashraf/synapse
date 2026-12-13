# Setup with the cloud profile

```sh
brew install python@3.14 podman node pnpm git gh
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
STACK_DEMO=1 STACK_MTLS=1 STUDIO_USE_ANT_LOGIN=1 scripts/stack.sh up
```

```sh
STACK_DEMO=1 STACK_MTLS=1 STUDIO_USE_ANT_LOGIN=1 scripts/stack.sh status
```

```sh
scripts/seed staff
```
