# Certificates and mutual TLS: do it by hand

These steps repeat the demo without the spec. Everything runs in a terminal in the repo checkout (it needs `.venv`).

## Steps

1. `.venv/bin/python scripts/pki.py status | head -7`. Expect the CA and leaves with hours left.
2. `.venv/bin/python scripts/prove_mtls_compose.py` (about a minute). Expect PASS for no client certificate, a certificate from another CA, a client that trusts another CA, and plain http, then `N/N checks passed`.

## Reset

The proof starts and removes only the compose project `synapse-mtls-test` (a scratch PKI in a temp folder). Project `synapse` is never touched.
