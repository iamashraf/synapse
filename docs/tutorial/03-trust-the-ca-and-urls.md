# 3. Trust the CA and find the URLs

Services talk over mutual TLS, using certificates from a local certificate authority (CA). Your browser and `curl` must trust that CA before the https pages work.

## Trust the CA

The public CA file is `<repo>/.pki/ca/ca.crt` (the `SYNAPSE_PKI_DIR` default). Add it to your login keychain as an SSL root. This needs no sudo.

```sh
security add-trusted-cert -p ssl -r trustRoot \
  -k ~/Library/Keychains/login.keychain-db <repo>/.pki/ca/ca.crt
```

`scripts/synapse trust-ca` prints this command and runs it with `--yes`; re-run it after a CA roll.

Check it with `curl`. Langfuse answers `200` on its health route.

```sh
curl -s -o /dev/null -w '%{http_code}\n' https://127.0.0.1:3000/api/public/health
```

Without the keychain, point one command at the file instead: `curl --cacert <repo>/.pki/ca/ca.crt ...`.

## URLs and ports

| What | URL |
|---|---|
| Customer page | http://help.localhost:8901/ |
| Console | http://localhost:8900/ |
| Caller simulator | http://localhost:8900/simulator |
| Langfuse | https://127.0.0.1:3000/ |
| LiveKit | wss://call.localhost:9980 |
| Call-state | https://127.0.0.1:8800/ |

- Use `127.0.0.1` for Langfuse, not `localhost`. The login cookie is bound to one host.
- Open the console at the exact address above. It refuses other host names.
- Call-state answers `403` on `/healthz` to anonymous callers. That means it is up and refusing, which is a pass.

Verified: rows 2, 3 and 4.

## Console over HTTPS

`STACK_MTLS=1 STACK_CONSOLE_TLS=1` also serves the console at `https://console.localhost:8943` through the `console-tls` sidecar. `http://127.0.0.1:8900` keeps working. See `docs/runbooks/secrets-rollout.md` before you recreate `console`.
